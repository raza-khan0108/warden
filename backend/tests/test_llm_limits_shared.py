"""Breaker + cooldown state shared through Redis by two manager instances (two processes in
production); fail-open to memory when Redis is down. Uses the compose Redis under a unique key
prefix per test; skipped when Redis is unreachable."""

import uuid

import pytest

from app.services.llm import ProviderSpec
from app.services.llm_limits import (
    FailOpenState,
    LimitManager,
    MemoryCounters,
    RedisState,
)

REDIS_URL = "redis://localhost:6379/15"


class Clock:
    def __init__(self):
        self.t = 5000.0

    def __call__(self):
        return self.t


@pytest.fixture
def redis_client():
    redis = pytest.importorskip("redis")
    c = redis.Redis.from_url(REDIS_URL, socket_connect_timeout=1, socket_timeout=1)
    try:
        c.ping()
    except Exception:  # noqa: BLE001
        pytest.skip("redis not reachable")
    return c


@pytest.fixture
def pair(redis_client):
    clock = Clock()
    prefix = f"test:{uuid.uuid4().hex}:"

    def make():
        return LimitManager(
            MemoryCounters(clock), clock=clock, breaker_failures=2,
            breaker_open_seconds=30, default_cooldown=60,
            state=RedisState(client=redis_client, prefix=prefix, clock=clock),
        )

    yield make(), make(), clock
    for k in redis_client.scan_iter(f"{prefix}*"):
        redis_client.delete(k)


def spec(name="a"):
    return ProviderSpec(name=name, model="m", data_policy="public_only", rpm=0, tpm=0, rpd=0)


def test_cooldown_shared_between_managers(pair):
    m1, m2, clock = pair
    m1.cool_down("a", 20)
    assert 19 <= m2.cooldown_remaining("a") <= 20
    assert m2.try_acquire(spec(), 10) == "cooldown"
    clock.t += 21
    assert m2.cooldown_remaining("a") == 0
    assert m2.try_acquire(spec(), 10) is None


def test_breaker_opened_by_one_is_open_for_other(pair):
    m1, m2, clock = pair
    m1.record_failure("a")
    assert m2.breaker_state("a") == "closed"
    m2.record_failure("a")  # failures accumulate across processes
    assert m1.breaker_state("a") == "open" and m2.breaker_state("a") == "open"
    assert m1.try_acquire(spec(), 1) == "breaker_open"
    clock.t += 31
    assert m2.breaker_state("a") == "half_open"


def test_single_half_open_probe_across_managers(pair):
    m1, m2, clock = pair
    m1.record_failure("a")
    m1.record_failure("a")
    clock.t += 31
    assert m1.try_acquire(spec(), 1) is None  # takes the probe
    assert m2.try_acquire(spec(), 1) == "breaker_open"  # second process must not probe
    m1.record_success("a")
    assert m2.breaker_state("a") == "closed"
    assert m2.try_acquire(spec(), 1) is None


def test_failed_probe_reopens_for_everyone(pair):
    m1, m2, clock = pair
    m1.record_failure("a")
    m1.record_failure("a")
    clock.t += 31
    assert m2.try_acquire(spec(), 1) is None
    m2.record_failure("a")
    assert m1.breaker_state("a") == "open"
    assert m1.try_acquire(spec(), 1) == "breaker_open"


def test_released_probe_lets_another_probe(pair):
    m1, m2, clock = pair
    m1.record_failure("a")
    m1.record_failure("a")
    clock.t += 31
    assert m1.try_acquire(spec(), 1) is None
    m1.release_probe("a")
    assert m2.try_acquire(spec(), 1) is None


def test_providers_isolated(pair):
    m1, m2, _ = pair
    m1.cool_down("a", 20)
    assert m2.cooldown_remaining("b") == 0


def test_fail_open_to_memory_when_redis_down():
    import redis

    clock = Clock()
    dead = redis.Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.2, socket_timeout=0.2)
    st = FailOpenState(RedisState(client=dead, prefix="x:", clock=clock), clock)
    m = LimitManager(MemoryCounters(clock), clock=clock, breaker_failures=2,
                     breaker_open_seconds=30, default_cooldown=60, state=st)
    m.cool_down("a", 10)
    assert 9 <= m.cooldown_remaining("a") <= 10
    m.record_failure("a")
    m.record_failure("a")
    assert m.breaker_state("a") == "open"
    assert m.try_acquire(spec(), 1) == "cooldown"
    clock.t += 31
    assert m.try_acquire(spec(), 1) is None  # half-open probe, memory-backed
    assert m.try_acquire(spec(), 1) == "breaker_open"
    m.record_success("a")
    assert m.breaker_state("a") == "closed"
