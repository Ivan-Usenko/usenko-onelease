"""Тести асинхронного клієнта з повторами.

Без мережі й без плагінів: відповіді дає httpx.MockTransport, корутину
запускає asyncio.run усередині звичайного тесту, а витримку замість
asyncio.sleep записує Recorder — тести нічого не чекають.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any

import httpx
import pytest

from onelease.errors import SourceError
from onelease.sources import async_client, http_client
from onelease.sources.async_client import aget_with_retries, make_async_client
from onelease.sources.http_client import RetryPolicy

BASE_URL = "http://api.test"
STEADY = RetryPolicy(attempts=3, backoff_base=0.5, backoff_max=8.0, jitter=0.0)


# ──────────────────────────────────────────────────────── допоміжне


class Recorder:
    """Підміна asyncio.sleep: не чекає, а запамʼятовує, скільки просили."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


def status(code: int, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(code, headers=headers, json={"error": code})


def ok() -> httpx.Response:
    return httpx.Response(200, json={"items": []})


class Script:
    """Асинхронний «сервер», що віддає відповіді або кидає збої по черзі."""

    def __init__(self, *steps: httpx.Response | httpx.TransportError) -> None:
        self._steps = list(steps)
        self.calls: list[httpx.Request] = []

    async def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if not self._steps:
            raise AssertionError("клієнт зробив більше запитів, ніж очікувалось")
        step = self._steps.pop(0)
        if isinstance(step, httpx.TransportError):
            raise step
        return step

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=BASE_URL, transport=httpx.MockTransport(self.handler))


def call(script: Script, policy: RetryPolicy, sleep: Recorder) -> httpx.Response:
    """Виконує один aget_with_retries до цього «сервера»."""

    async def run() -> httpx.Response:
        async with script.client() as client:
            return await aget_with_retries(client, "/listings", policy, sleep=sleep)

    return asyncio.run(run())


# ───────────────────────────────────────────── успіх і коди відповіді


def test_success_is_requested_exactly_once() -> None:
    script, sleep = Script(ok()), Recorder()
    assert call(script, STEADY, sleep).status_code == 200
    assert len(script.calls) == 1
    assert sleep.waits == []


def test_params_reach_the_server() -> None:
    script = Script(ok())

    async def run() -> None:
        async with script.client() as client:
            await aget_with_retries(client, "/listings", STEADY, params={"page": 3, "per_page": 50})

    asyncio.run(run())
    assert script.calls[0].url.params["page"] == "3"
    assert script.calls[0].url.params["per_page"] == "50"


@pytest.mark.parametrize("code", [429, 500, 502, 503, 504])
def test_retryable_status_is_retried(code: int) -> None:
    script, sleep = Script(status(code), ok()), Recorder()
    assert call(script, STEADY, sleep).status_code == 200
    assert len(script.calls) == 2
    assert sleep.waits == [0.5]


@pytest.mark.parametrize("code", [400, 401, 403, 404, 422])
def test_client_error_is_not_retried(code: int) -> None:
    script, sleep = Script(status(code)), Recorder()
    with pytest.raises(SourceError, match=f"HTTP {code}"):
        call(script, STEADY, sleep)
    assert len(script.calls) == 1
    assert sleep.waits == []


def test_retries_are_exhausted() -> None:
    script, sleep = Script(status(503), status(503), status(503)), Recorder()
    with pytest.raises(SourceError, match="вичерпано 3 спроб"):
        call(script, STEADY, sleep)
    assert len(script.calls) == 3
    assert sleep.waits == [0.5, 1.0]


# ───────────────────────────────────────────────────── мережеві збої


def test_transport_error_is_retried() -> None:
    script, sleep = Script(httpx.ConnectError("відмова"), ok()), Recorder()
    assert call(script, STEADY, sleep).status_code == 200
    assert sleep.waits == [0.5]


def test_transport_error_is_kept_as_cause() -> None:
    last = httpx.ReadTimeout("третій таймаут")
    script = Script(httpx.ConnectError("1"), httpx.ConnectError("2"), last)
    with pytest.raises(SourceError) as info:
        call(script, STEADY, Recorder())
    assert info.value.__cause__ is last


# ─────────────────────────────────────────────── витримка й Retry-After


def test_backoff_grows_and_is_capped() -> None:
    script, sleep = Script(*[status(500)] * 6), Recorder()
    policy = RetryPolicy(attempts=6, backoff_base=0.5, backoff_max=3.0, jitter=0.0)
    with pytest.raises(SourceError):
        call(script, policy, sleep)
    assert sleep.waits == [0.5, 1.0, 2.0, 3.0, 3.0]


def test_retry_after_seconds_wins() -> None:
    script, sleep = Script(status(429, {"Retry-After": "7"}), ok()), Recorder()
    call(script, STEADY, sleep)
    assert sleep.waits == [7.0]


def test_retry_after_date_wins() -> None:
    moment = datetime.now(UTC) + timedelta(seconds=30)
    header = format_datetime(moment, usegmt=True)
    script, sleep = Script(status(503, {"Retry-After": header}), ok()), Recorder()
    call(script, STEADY, sleep)
    assert sleep.waits[0] == pytest.approx(30, abs=2)


# ───────────────────────────────────────────────────── цикл подій


def test_waiting_does_not_block_the_event_loop() -> None:
    """Пауза між спробами має звільняти цикл подій для інших задач."""
    script = Script(status(500), ok())
    order: list[str] = []
    policy = RetryPolicy(attempts=2, backoff_base=0.05, backoff_max=0.05, jitter=0.0)

    async def request(client: httpx.AsyncClient) -> None:
        await aget_with_retries(client, "/listings", policy)  # справжній asyncio.sleep
        order.append("запит")

    async def neighbour() -> None:
        await asyncio.sleep(0)
        order.append("сусідня задача")

    async def go() -> list[str]:
        async with script.client() as client:
            await asyncio.gather(request(client), neighbour())
        return order

    assert asyncio.run(go()) == ["сусідня задача", "запит"]


# ────────────────────────────────────────── спільна політика й клієнт


def test_policy_is_shared_not_copied() -> None:
    """Асинхронний клієнт імпортує політику, а не має власної копії."""
    for name in ("RetryPolicy", "RETRYABLE_STATUS", "retry_after"):
        assert getattr(async_client, name) is getattr(http_client, name)


def test_pool_matches_concurrency() -> None:
    client = make_async_client(BASE_URL, concurrency=7)
    pool: Any = client._transport._pool  # type: ignore[attr-defined]
    assert pool._max_connections == 7
    assert pool._max_keepalive_connections == 7
    asyncio.run(client.aclose())


@pytest.mark.parametrize("concurrency", [0, -1])
def test_concurrency_must_be_positive(concurrency: int) -> None:
    with pytest.raises(ValueError):
        make_async_client(BASE_URL, concurrency=concurrency)


@pytest.mark.parametrize(
    "token, header",
    [
        ("s3cr3t", "Bearer s3cr3t"),
        (None, None),
        ("", None),
    ],
)
def test_token_header(token: str | None, header: str | None) -> None:
    seen: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return ok()

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with make_async_client(BASE_URL, token, transport=transport) as client:
            await client.get("/listings")

    asyncio.run(run())
    assert seen[0].headers.get("Authorization") == header
