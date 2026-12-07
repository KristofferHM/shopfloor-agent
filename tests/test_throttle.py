"""The NVIDIA provider's throttle and retries, on a fake clock with fake responses.

Nothing here sleeps for real and nothing opens a socket: ``send`` returns ``httpx.Response``
objects built in memory.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import random
from typing import Any

import anyio
import httpx
import pytest

from shopfloor.agent.providers import (
    ATTEMPTS_ON_5XX,
    ATTEMPTS_ON_429,
    BACKOFF_CAP_SECONDS,
    KEY_ENV,
    MODEL_ENV,
    REQUESTS_PER_MINUTE,
    SHARED_LIMITER,
    NvidiaProvider,
    ProviderError,
    ProviderRateLimited,
    ProviderRejected,
    ProviderUnavailable,
    RateLimiter,
    RetryStats,
    backoff_seconds,
    retry_after_seconds,
    send_with_retries,
)


class FakeTime:
    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def responses(*items: Any) -> tuple[Callable[[], Any], list[int]]:
    """A ``send`` that returns (or raises) each item in turn, and a list of the attempts made."""
    queue = list(items)
    made: list[int] = []

    async def send() -> httpx.Response:
        made.append(1)
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        status, headers = item if isinstance(item, tuple) else (item, {})
        return httpx.Response(status, headers=headers, text=f"status {status}")

    return send, made


def run(send: Callable[[], Any], limiter_time: FakeTime, backoff_time: FakeTime, **kw: Any) -> Any:
    limiter = RateLimiter(clock=limiter_time.clock, sleep=limiter_time.sleep)

    async def main() -> Any:
        return await send_with_retries(
            send, limiter=limiter, sleep=backoff_time.sleep, rng=random.Random(3), **kw
        )

    return anyio.run(main), limiter


# -- the bucket -----------------------------------------------------------------------------------


def test_the_bucket_never_exceeds_the_rate_in_any_minute() -> None:
    t = FakeTime()
    limiter = RateLimiter(clock=t.clock, sleep=t.sleep)
    rng = random.Random(0)

    async def main() -> None:
        for _ in range(300):
            await limiter.acquire()
            t.now += rng.choice([0.0, 0.0, 0.3, 1.0, 2.5])  # callers of varying speed

    anyio.run(main)
    assert REQUESTS_PER_MINUTE == 35
    sent = limiter.sent
    assert len(sent) == 300
    for start in sent:
        assert sum(start <= s < start + 60 for s in sent) <= 35
    assert all(b - a >= 60 / 35 for a, b in zip(sent, sent[1:], strict=False))
    assert limiter.spacing()["min_spacing_seconds"] >= 1.714285


def test_a_slow_caller_is_not_held_back() -> None:
    t = FakeTime()
    limiter = RateLimiter(clock=t.clock, sleep=t.sleep)

    async def main() -> None:
        for _ in range(5):
            await limiter.acquire()
            t.now += 5.0

    anyio.run(main)
    assert t.slept == [] and limiter.waited == 0


def test_the_limiter_is_shared_by_every_provider_in_the_process() -> None:
    env = {KEY_ENV: "nvapi-test-0000000000", MODEL_ENV: "some/model"}
    a, b = NvidiaProvider(env), NvidiaProvider(env)
    assert a.limiter is b.limiter is SHARED_LIMITER
    report = a.throttle_report()
    assert {"requests", "min_spacing_seconds", "retries", "gave_up"} <= set(report)
    assert "nvapi-test" not in repr(report)


# -- retries --------------------------------------------------------------------------------------


def test_retry_after_seven_waits_seven_seconds() -> None:
    lt, bt = FakeTime(), FakeTime()
    send, made = responses((429, {"Retry-After": "7"}), 200)
    stats = RetryStats()
    r, limiter = run(send, lt, bt, stats=stats)
    assert r.status_code == 200 and len(made) == 2
    assert bt.slept == [7.0]
    assert stats.to_dict() == {
        "attempts": 2,
        "retries": {"429": 1},
        "backoff_wait_seconds": 7.0,
        "gave_up": {},
    }
    assert len(limiter.sent) == 2


def test_retry_after_as_an_http_date() -> None:
    now = datetime(2026, 12, 7, 9, 0, 0, tzinfo=UTC)
    assert retry_after_seconds("Mon, 07 Dec 2026 09:00:12 GMT", now) == 12.0
    assert retry_after_seconds("Mon, 07 Dec 2026 08:00:00 GMT", now) == 0.0
    assert retry_after_seconds("soon", now) is None and retry_after_seconds(None) is None


def test_backoff_doubles_with_jitter_and_caps() -> None:
    rng = random.Random(5)
    for retry, base in [(1, 1.0), (2, 2.0), (3, 4.0), (4, 8.0), (5, 16.0)]:
        assert base <= backoff_seconds(retry, rng) <= 1.25 * base
    assert BACKOFF_CAP_SECONDS == 30
    assert all(backoff_seconds(n, rng) <= 30.0 for n in range(6, 40))
    assert backoff_seconds(12, rng) == 30.0


def test_429_without_retry_after_backs_off_and_gives_up_after_six_attempts() -> None:
    lt, bt = FakeTime(), FakeTime()
    send, made = responses(*[429] * 10)
    stats = RetryStats()
    with pytest.raises(ProviderRateLimited, match=r"HTTP 429.*gave up after 6 attempts"):
        run(send, lt, bt, stats=stats)
    assert ATTEMPTS_ON_429 == 6 and len(made) == 6
    assert len(bt.slept) == 5
    for retry, waited in enumerate(bt.slept, start=1):
        base = min(2.0 ** (retry - 1), 30.0)
        assert base <= waited <= min(30.0, 1.25 * base)
    assert stats.gave_up == {"429": 1}


def test_5xx_is_retried_fewer_times() -> None:
    lt, bt = FakeTime(), FakeTime()
    send, made = responses(503, 503, 503, 200)
    with pytest.raises(ProviderUnavailable, match="HTTP 503.*gave up after 3 attempts"):
        run(send, lt, bt)
    assert ATTEMPTS_ON_5XX == 3 and len(made) == 3 and len(bt.slept) == 2
    send, made = responses(502, 200)
    r, _ = run(send, FakeTime(), FakeTime())
    assert r.status_code == 200 and len(made) == 2


def test_transport_failures_are_retried_like_5xx() -> None:
    send, made = responses(*[httpx.ConnectError("down")] * 5)
    with pytest.raises(ProviderUnavailable, match="ConnectError"):
        run(send, FakeTime(), FakeTime())
    assert len(made) == 3


@pytest.mark.parametrize("status", [400, 401, 404, 422])
def test_a_client_error_is_not_retried(status: int) -> None:
    bt = FakeTime()
    send, made = responses(status, 200)
    with pytest.raises(ProviderRejected, match=f"HTTP {status}"):
        run(send, FakeTime(), bt)
    assert len(made) == 1 and bt.slept == []
    assert issubclass(ProviderRejected, ProviderError)
