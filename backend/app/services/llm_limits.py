"""Per-provider rate limits (RPM / TPM / RPD), Retry-After cooldowns and a circuit breaker.

Counters are fixed windows: Redis (shared by backend and worker; INCRBY + EXPIRE in one
MULTI) or in-memory (tests, and when Redis is unreachable: fail open to in-memory, logged
once). Cooldowns and breaker state live in Redis too (atomic Lua transitions, so one half-open
probe across all processes) and fail open to in-process memory the same way.
Limits come from config/env, never from code.
A limit of 0 means unlimited. Nothing here sees request text.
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
    probing_at: float | None = None  # when the in-flight half-open probe started


class MemoryState:
    """Cooldowns + circuit breakers held in process memory."""

    def __init__(self, clock: Clock = time.time):
        self._clock = clock
        self._cooldowns: dict[str, float] = {}
        self._breakers: dict[str, _Breaker] = {}
        self._lock = threading.Lock()

    def set_cooldown(self, provider: str, until: float) -> None:
        with self._lock:
            self._cooldowns[provider] = until

    def cooldown_until(self, provider: str) -> float:
        with self._lock:
            return self._cooldowns.get(provider, 0.0)

    def opened_at(self, provider: str) -> float | None:
        with self._lock:
            b = self._breakers.get(provider)
            return b.opened_at if b else None

    def breaker_allows(self, provider: str, open_for: float) -> bool:
        """Closed: yes. Open: no. Half-open: exactly one probe at a time (a probe older than
        `open_for` is presumed lost and replaced)."""
        now = self._clock()
        with self._lock:
            b = self._breakers.setdefault(provider, _Breaker())
            if b.opened_at is None:
                return True
            if now - b.opened_at < open_for:
                return False
            if b.probing_at is not None and now - b.probing_at < open_for:
                return False
            b.probing_at = now
            return True

    def record_success(self, provider: str) -> None:
        with self._lock:
            self._breakers[provider] = _Breaker()

    def record_failure(self, provider: str, threshold: int, open_for: float = 0.0) -> None:
        now = self._clock()
        with self._lock:
            b = self._breakers.setdefault(provider, _Breaker())
            was_probe = b.probing_at is not None
            b.probing_at = None
            b.failures += 1
            if was_probe or b.failures >= threshold:
                b.opened_at = now

    def release_probe(self, provider: str) -> None:
        with self._lock:
            b = self._breakers.get(provider)
            if b is not None:
                b.probing_at = None


_LUA_ALLOWS = """
local oa = redis.call('HGET', KEYS[1], 'opened_at')
if not oa then return 1 end
local now, open_for = tonumber(ARGV[1]), tonumber(ARGV[2])
if now - tonumber(oa) < open_for then return 0 end
local pa = redis.call('HGET', KEYS[1], 'probing_at')
if pa and now - tonumber(pa) < open_for then return 0 end
redis.call('HSET', KEYS[1], 'probing_at', ARGV[1])
redis.call('EXPIRE', KEYS[1], ARGV[3])
return 1
"""

_LUA_FAILURE = """
local was_probe = redis.call('HEXISTS', KEYS[1], 'probing_at')
redis.call('HDEL', KEYS[1], 'probing_at')
local f = redis.call('HINCRBY', KEYS[1], 'failures', 1)
if was_probe == 1 or f >= tonumber(ARGV[2]) then
  redis.call('HSET', KEYS[1], 'opened_at', ARGV[1])
end
redis.call('EXPIRE', KEYS[1], ARGV[3])
return f
"""


class RedisState:
    """Cooldowns + breakers in Redis so every worker/process shares them. Values are timestamps
    from the manager's clock; transitions are atomic Lua scripts."""

    def __init__(self, url: str = "", client=None, prefix: str = "warden:llm:state:",
                 clock: Clock = time.time):
        if client is None:
            import redis

            client = redis.Redis.from_url(url, socket_connect_timeout=1, socket_timeout=1)
        self._r = client
        self._p = prefix
        self._clock = clock
        self._allows = client.register_script(_LUA_ALLOWS)
        self._failure = client.register_script(_LUA_FAILURE)

    def _cd(self, provider: str) -> str:
        return f"{self._p}cooldown:{provider}"

    def _br(self, provider: str) -> str:
        return f"{self._p}breaker:{provider}"

    def set_cooldown(self, provider: str, until: float) -> None:
        ttl = max(int(until - self._clock()) + 5, 5)
        self._r.set(self._cd(provider), repr(float(until)), ex=ttl)

    def cooldown_until(self, provider: str) -> float:
        v = self._r.get(self._cd(provider))
        return float(v) if v else 0.0

    def opened_at(self, provider: str) -> float | None:
        v = self._r.hget(self._br(provider), "opened_at")
        return float(v) if v else None

    def breaker_allows(self, provider: str, open_for: float) -> bool:
        ttl = int(open_for * 10) + 60
        return bool(self._allows(keys=[self._br(provider)], args=[self._clock(), open_for, ttl]))

    def record_success(self, provider: str) -> None:
        self._r.unlink(self._br(provider))

    def record_failure(self, provider: str, threshold: int, open_for: float) -> None:
        self._failure(
            keys=[self._br(provider)], args=[self._clock(), threshold, int(open_for * 10) + 60]
        )

    def release_probe(self, provider: str) -> None:
        self._r.hdel(self._br(provider), "probing_at")


class FailOpenState:
    """Redis first; on any Redis error fall back to in-process memory (logged once)."""

    def __init__(self, primary: RedisState, clock: Clock = time.time,
                 fallback: MemoryState | None = None):
        self._primary = primary
        self._clock = clock
        self._fallback = fallback or MemoryState(clock)
        self._warned = False

    def _warn(self, exc: Exception) -> None:
        if not self._warned:
            self._warned = True
            log.warning("llm limits: redis down (%s); breaker/cooldown in memory",
                        type(exc).__name__)

    def set_cooldown(self, provider: str, until: float) -> None:
        self._fallback.set_cooldown(provider, until)  # also kept locally: survives an outage
        try:
            self._primary.set_cooldown(provider, until)
        except Exception as exc:  # noqa: BLE001
            self._warn(exc)

    def cooldown_until(self, provider: str) -> float:
        local = self._fallback.cooldown_until(provider)
        try:
            return max(local, self._primary.cooldown_until(provider))
        except Exception as exc:  # noqa: BLE001
            self._warn(exc)
            return local

    def opened_at(self, provider: str) -> float | None:
        try:
            return self._primary.opened_at(provider)
        except Exception as exc:  # noqa: BLE001
            self._warn(exc)
            return self._fallback.opened_at(provider)

    def breaker_allows(self, provider: str, open_for: float) -> bool:
        try:
            return self._primary.breaker_allows(provider, open_for)
        except Exception as exc:  # noqa: BLE001
            self._warn(exc)
            return self._fallback.breaker_allows(provider, open_for)

    def record_success(self, provider: str) -> None:
        self._fallback.record_success(provider)
        try:
            self._primary.record_success(provider)
        except Exception as exc:  # noqa: BLE001
            self._warn(exc)

    def record_failure(self, provider: str, threshold: int, open_for: float) -> None:
        try:
            self._primary.record_failure(provider, threshold, open_for)
        except Exception as exc:  # noqa: BLE001
            self._warn(exc)
            self._fallback.record_failure(provider, threshold, open_for)

    def release_probe(self, provider: str) -> None:
        try:
            self._primary.release_probe(provider)
        except Exception as exc:  # noqa: BLE001
            self._warn(exc)
            self._fallback.release_probe(provider)


class LimitManager:
    def __init__(
        self,
        counters=None,
        *,
        clock: Clock = time.time,
        breaker_failures: int | None = None,
        breaker_open_seconds: float | None = None,
        default_cooldown: float | None = None,
        state=None,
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
        # Breaker/cooldown state: shared (Redis, fail-open) or in-process memory.
        self._state = state if state is not None else MemoryState(clock)

    # -- cooldown -------------------------------------------------------------------------
    def cool_down(self, provider: str, seconds: float | None) -> None:
        secs = self._default_cooldown if seconds is None else seconds
        self._state.set_cooldown(provider, self._clock() + max(secs, 0.0))

    def cooldown_remaining(self, provider: str) -> float:
        return max(self._state.cooldown_until(provider) - self._clock(), 0.0)

    # -- breaker --------------------------------------------------------------------------
    def breaker_state(self, provider: str) -> str:
        opened = self._state.opened_at(provider)
        if opened is None:
            return "closed"
        if self._clock() - opened >= self._open_for:
            return "half_open"
        return "open"

    def _breaker_allows(self, provider: str) -> bool:
        return self._state.breaker_allows(provider, self._open_for)

    def record_success(self, provider: str) -> None:
        self._state.record_success(provider)

    def record_failure(self, provider: str) -> None:
        self._state.record_failure(provider, self._threshold, self._open_for)

    def release_probe(self, provider: str) -> None:
        """A half-open probe that ended without a verdict (e.g. client error)."""
        self._state.release_probe(provider)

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
            if s.env == "test":
                _manager = LimitManager(MemoryCounters())
            else:
                _manager = LimitManager(
                    FailOpenCounters(RedisCounters(s.redis_url)),
                    state=FailOpenState(RedisState(s.redis_url)),
                )
        return _manager


def reset_limit_manager() -> None:
    global _manager
    with _manager_lock:
        _manager = None
