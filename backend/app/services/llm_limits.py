"""Per-provider rate limits (RPM / TPM / RPD), Retry-After cooldowns and a circuit breaker.

Counters are fixed windows: Redis (shared by backend and worker; INCRBY + EXPIRE in one
MULTI) or in-memory (tests, and when Redis is unreachable: fail open to in-memory, logged
once). Cooldowns and breaker state are in-process only. Limits come from config/env, never
from code. A limit of 0 means unlimited. Nothing here sees request text.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from app.config import get_settings
from app.services.llm import ProviderSpec

log = logging.getLogger(__name__)

Clock = Callable[[], float]


class MemoryCounters:
    """Fixed-window counters held in process memory."""

    def __init__(self, clock: Clock = time.time):
        self._clock = clock
        self._data: dict[str, tuple[float, int]] = {}  # key -> (expires_at, count)
        self._lock = threading.Lock()

    def incr(self, key: str, window: int, amount: int = 1) -> int:
        now = self._clock()
        with self._lock:
            exp, cnt = self._data.get(key, (0.0, 0))
            if exp <= now:
                exp, cnt = now + window, 0
            cnt += amount
            self._data[key] = (exp, cnt)
            if len(self._data) > 4096:
                self._data = {k: v for k, v in self._data.items() if v[0] > now}
            return cnt


class RedisCounters:
    def __init__(self, url: str, client=None):
        if client is None:
            import redis

            client = redis.Redis.from_url(url, socket_connect_timeout=1, socket_timeout=1)
        self._r = client

    def incr(self, key: str, window: int, amount: int = 1) -> int:
        pipe = self._r.pipeline(transaction=True)
        pipe.incrby(key, amount)
        pipe.expire(key, window + 1, nx=True)
        return int(pipe.execute()[0])


class FailOpenCounters:
    """Redis first; on any Redis error fall back to in-memory (logged once)."""

    def __init__(self, primary, fallback: MemoryCounters | None = None):
        self._primary = primary
        self._fallback = fallback or MemoryCounters()
        self._warned = False

    def incr(self, key: str, window: int, amount: int = 1) -> int:
        try:
            return self._primary.incr(key, window, amount)
        except Exception as exc:  # noqa: BLE001
            if not self._warned:
                self._warned = True
                log.warning("llm limits: redis down (%s); using memory", type(exc).__name__)
            return self._fallback.incr(key, window, amount)


@dataclass
class _Breaker:
    failures: int = 0
    opened_at: float | None = None
    probing: bool = False


class LimitManager:
    def __init__(
        self,
        counters=None,
        *,
        clock: Clock = time.time,
        breaker_failures: int | None = None,
        breaker_open_seconds: float | None = None,
        default_cooldown: float | None = None,
    ):
        s = get_settings()
        self._clock = clock
        self._counters = counters or MemoryCounters(clock)
        self._threshold = (
            breaker_failures if breaker_failures is not None else s.llm_breaker_failures
        )
        self._open_for = (
            breaker_open_seconds if breaker_open_seconds is not None else s.llm_breaker_open_seconds
        )
        self._default_cooldown = (
            default_cooldown if default_cooldown is not None else s.llm_default_cooldown_seconds
        )
        self._cooldowns: dict[str, float] = {}
        self._breakers: dict[str, _Breaker] = {}
        self._lock = threading.Lock()

    # -- cooldown -------------------------------------------------------------------------
    def cool_down(self, provider: str, seconds: float | None) -> None:
        secs = self._default_cooldown if seconds is None else seconds
        with self._lock:
            self._cooldowns[provider] = self._clock() + max(secs, 0.0)

    def cooldown_remaining(self, provider: str) -> float:
        with self._lock:
            return max(self._cooldowns.get(provider, 0.0) - self._clock(), 0.0)

    # -- breaker --------------------------------------------------------------------------
    def breaker_state(self, provider: str) -> str:
        with self._lock:
            b = self._breakers.get(provider)
            if b is None or b.opened_at is None:
                return "closed"
            if self._clock() - b.opened_at >= self._open_for:
                return "half_open"
            return "open"

    def _breaker_allows(self, provider: str) -> bool:
        """Closed: yes. Open: no. Half-open: exactly one probe at a time."""
        with self._lock:
            b = self._breakers.setdefault(provider, _Breaker())
            if b.opened_at is None:
                return True
            if self._clock() - b.opened_at < self._open_for:
                return False
            if b.probing:
                return False
            b.probing = True
            return True

    def record_success(self, provider: str) -> None:
        with self._lock:
            self._breakers[provider] = _Breaker()

    def record_failure(self, provider: str) -> None:
        with self._lock:
            b = self._breakers.setdefault(provider, _Breaker())
            was_probe = b.probing
            b.probing = False
            b.failures += 1
            if was_probe or b.failures >= self._threshold:
                b.opened_at = self._clock()

    def release_probe(self, provider: str) -> None:
        """A half-open probe that ended without a verdict (e.g. client error)."""
        with self._lock:
            b = self._breakers.get(provider)
            if b is not None:
                b.probing = False

    # -- windows --------------------------------------------------------------------------
    def try_acquire(self, spec: ProviderSpec, est_tokens: int) -> str | None:
        """Reserve one request (+ est_tokens) against RPM/TPM/RPD. Returns None when allowed,
        else a short reason: cooldown | breaker_open | rpm | tpm | rpd. A rejected request
        does not consume budget."""
        p = spec.name
        if self.cooldown_remaining(p) > 0:
            return "cooldown"
        checks = (
            ("rpm", spec.rpm, 60, 1),
            ("tpm", spec.tpm, 60, max(est_tokens, 1)),
            ("rpd", spec.rpd, 86400, 1),
        )
        taken: list[tuple[str, int, int]] = []
        for label, limit, window, amount in checks:
            if limit <= 0:
                continue
            key = f"warden:llm:{p}:{label}"
            if self._counters.incr(key, window, amount) > limit:
                self._counters.incr(key, window, -amount)
                for k, w, a in taken:
                    self._counters.incr(k, w, -a)
                return label
            taken.append((key, window, amount))
        if not self._breaker_allows(p):
            for k, w, a in taken:
                self._counters.incr(k, w, -a)
            return "breaker_open"
        return None


_manager: LimitManager | None = None
_manager_lock = threading.Lock()


def get_limit_manager() -> LimitManager:
    """Process-wide manager: Redis counters (fail-open to memory) outside tests."""
    global _manager
    with _manager_lock:
        if _manager is None:
            s = get_settings()
            counters = MemoryCounters() if s.env == "test" else FailOpenCounters(
                RedisCounters(s.redis_url)
            )
            _manager = LimitManager(counters)
        return _manager


def reset_limit_manager() -> None:
    global _manager
    with _manager_lock:
        _manager = None
