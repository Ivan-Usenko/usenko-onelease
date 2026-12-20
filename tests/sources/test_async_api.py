"""Тести асинхронного джерела AsyncApiSource.

Recorder — підставний сервер на MockTransport з асинхронним обробником.
Він рахує, які сторінки запитано й скільки запитів виконується
одночасно, і запамʼятовує максимум: так перевіряється семафор.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from onelease.errors import SourceError
from onelease.services.ports import Source
from onelease.sources.async_api import MAX_PAGES, AsyncApiSource
from onelease.sources.http_client import RetryPolicy

BASE_URL = "http://api.test"
FAST = RetryPolicy(attempts=3, backoff_base=0.0, backoff_max=0.0, jitter=0.0)


def listings(count: int) -> list[dict[str, Any]]:
    return [
        {"title": f"flat {i}", "company": "Оселя", "price": 10000 + i, "city": "Київ"}
        for i in range(count)
    ]


class Recorder:
    """Підставний посторінковий API, що рахує одночасні запити."""

    def __init__(
        self,
        total: int,
        page_size: int = 100,
        *,
        latency: float = 0.0,
        with_total: bool = True,
        fail_pages: dict[int, list[int]] | None = None,
        reported_total: Any = None,
    ) -> None:
        self.items = listings(total)
        self.page_size = page_size
        self.latency = latency
        self.with_total = with_total
        # номер сторінки → коди, які вона віддаватиме по черзі перед успіхом
        self.fail_pages = fail_pages or {}
        self.reported_total = total if reported_total is None else reported_total
        self.pages: list[int] = []
        self.in_flight = 0
        self.peak = 0

    async def handler(self, request: httpx.Request) -> httpx.Response:
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        try:
            page = int(request.url.params["page"])
            per_page = int(request.url.params["per_page"])
            assert per_page == self.page_size
            self.pages.append(page)
            if self.latency:
                await asyncio.sleep(self.latency)
            failures = self.fail_pages.get(page)
            if failures:
                return httpx.Response(failures.pop(0), json={"error": "збій"})
            start = (page - 1) * per_page
            body: dict[str, Any] = {"items": self.items[start : start + per_page]}
            if self.with_total:
                body["total"] = self.reported_total
            return httpx.Response(200, json=body)
        finally:
            self.in_flight -= 1

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=BASE_URL, transport=httpx.MockTransport(self.handler))


def collect(recorder: Recorder, **kwargs: Any) -> list[dict[str, Any]]:
    """Запускає fetch_all до підставного сервера й повертає записи."""
    kwargs.setdefault("policy", FAST)
    kwargs.setdefault("page_size", recorder.page_size)

    async def run() -> list[dict[str, Any]]:
        async with recorder.client() as client:
            return await AsyncApiSource(client, **kwargs).fetch_all()

    return asyncio.run(run())


# ──────────────────────────────────────────────────── повнота й порядок


def test_all_pages_are_collected() -> None:
    assert len(collect(Recorder(total=250, page_size=100))) == 250


def test_order_matches_sequential_reading() -> None:
    """Сторінки приходять у різному порядку, записи — ні."""
    recorder = Recorder(total=1000, page_size=50, latency=0.001)
    rows = collect(recorder, concurrency=10)
    assert rows == recorder.items


def test_each_page_requested_exactly_once() -> None:
    recorder = Recorder(total=250, page_size=100)
    collect(recorder)
    assert sorted(recorder.pages) == [1, 2, 3]


def test_exact_multiple_needs_no_extra_page() -> None:
    """При total = 200 третьої, порожньої сторінки не запитують."""
    recorder = Recorder(total=200, page_size=100)
    assert len(collect(recorder)) == 200
    assert sorted(recorder.pages) == [1, 2]


def test_empty_source_gives_empty_list() -> None:
    recorder = Recorder(total=0)
    assert collect(recorder) == []
    assert recorder.pages == [1]


def test_single_page_is_read_once() -> None:
    recorder = Recorder(total=40, page_size=100)
    assert len(collect(recorder)) == 40
    assert recorder.pages == [1]


# ─────────────────────────────────────────────────────────── семафор


def test_semaphore_limits_simultaneous_requests() -> None:
    """Понад задану межу одночасних запитів бути не має."""
    recorder = Recorder(total=2000, page_size=100, latency=0.01)
    collect(recorder, concurrency=3)
    assert recorder.peak <= 3


def test_requests_really_run_in_parallel() -> None:
    """Межу не лише не перевищено, а й досягнуто: запити справді паралельні."""
    recorder = Recorder(total=2000, page_size=100, latency=0.01)
    collect(recorder, concurrency=5)
    assert recorder.peak == 5


def test_concurrency_one_is_sequential() -> None:
    recorder = Recorder(total=500, page_size=100, latency=0.005)
    collect(recorder, concurrency=1)
    assert recorder.peak == 1


# ──────────────────────────────────────────────────── total та межі


def test_missing_total_is_a_clear_error() -> None:
    recorder = Recorder(total=250, page_size=100, with_total=False)
    with pytest.raises(SourceError, match="не повідомляє total"):
        collect(recorder)
    assert recorder.pages == [1]


def test_missing_total_with_short_first_page_is_fine() -> None:
    """Неповна перша сторінка очевидно єдина — total не потрібен."""
    recorder = Recorder(total=30, page_size=100, with_total=False)
    assert len(collect(recorder)) == 30


@pytest.mark.parametrize("bad_total", [-5, "багато", 12.5])
def test_invalid_total_is_an_error(bad_total: Any) -> None:
    recorder = Recorder(total=250, page_size=100, reported_total=bad_total)
    with pytest.raises(SourceError, match="некоректне total"):
        collect(recorder)


def test_max_pages_guard() -> None:
    """Неправдоподібне total не має породити тисячі задач."""
    recorder = Recorder(total=100, page_size=100, reported_total=(MAX_PAGES + 1) * 100)
    with pytest.raises(SourceError, match="більше за межу"):
        collect(recorder)
    assert recorder.pages == [1]


# ───────────────────────────────────────────────────────────── помилки


def test_error_on_any_page_stops_collection() -> None:
    recorder = Recorder(total=500, page_size=100, fail_pages={3: [404]})
    with pytest.raises(SourceError, match="HTTP 404"):
        collect(recorder)


def test_failed_page_is_retried() -> None:
    recorder = Recorder(total=300, page_size=100, fail_pages={2: [500, 503]})
    rows = collect(recorder)
    assert rows == recorder.items
    assert recorder.pages.count(2) == 3


def test_non_json_body_is_an_error() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"{'not': json")

    async def run() -> list[dict[str, Any]]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(base_url=BASE_URL, transport=transport) as c:
            return await AsyncApiSource(c, policy=FAST).fetch_all()

    with pytest.raises(SourceError, match="не є JSON"):
        asyncio.run(run())


def run_with_payload(payload: Any) -> list[dict[str, Any]]:
    """fetch_all до сервера, який на будь-яку сторінку віддає `payload`."""

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    async def run() -> list[dict[str, Any]]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(base_url=BASE_URL, transport=transport) as c:
            return await AsyncApiSource(c, policy=FAST).fetch_all()

    return asyncio.run(run())


def test_plain_short_list_is_accepted() -> None:
    assert run_with_payload(listings(3)) == listings(3)


@pytest.mark.parametrize("payload", [{"data": []}, {"items": "ні"}, 42])
def test_unexpected_payload_is_an_error(payload: Any) -> None:
    with pytest.raises(SourceError, match="неочікувана структура"):
        run_with_payload(payload)


# ─────────────────────────────────────────────── протокол і міст


def test_read_is_a_sync_bridge_and_closes_client() -> None:
    recorder = Recorder(total=250, page_size=100)
    client = recorder.client()
    source: Source = AsyncApiSource(client, policy=FAST, name="rentals")

    rows = list(source.read())  # жодного await: конвеєр синхронний

    assert source.name == "rentals"
    assert rows == recorder.items
    assert client.is_closed


def test_constructor_rejects_nonsense() -> None:
    with pytest.raises(ValueError, match="page_size"):
        AsyncApiSource(httpx.AsyncClient(), page_size=0)
    with pytest.raises(ValueError, match="concurrency"):
        AsyncApiSource(httpx.AsyncClient(), concurrency=0)
