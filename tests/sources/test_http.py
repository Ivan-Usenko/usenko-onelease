"""Тести HTTP-клієнта з повторами та джерела ApiSource.

Жоден тест не звертається до мережі: усі відповіді дає httpx.MockTransport,
а витримку замість time.sleep записує Recorder — тести не чекають.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from onelease.errors import SourceError
from onelease.sources.api import ApiSource
from onelease.sources.http_client import (
    RETRYABLE_STATUS,
    RetryPolicy,
    get_with_retries,
    make_client,
    mask,
    retry_after,
)

BASE_URL = "http://api.test"

# Політика без витримки й без розкиду: для тестів, де час не важливий.
FAST = RetryPolicy(attempts=3, backoff_base=0.0, backoff_max=0.0, jitter=0.0)

# Політика з передбачуваною витримкою: 0.5, 1.0, 2.0, ...
STEADY = RetryPolicy(attempts=3, backoff_base=0.5, backoff_max=8.0, jitter=0.0)


# ──────────────────────────────────────────────────────── допоміжне


class Recorder:
    """Підміна time.sleep: не чекає, а запамʼятовує, скільки просили."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


def status(code: int, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(code, headers=headers, json={"error": code})


def ok(payload: Any = None) -> httpx.Response:
    return httpx.Response(200, json={"items": []} if payload is None else payload)


def client_returning(
    *steps: httpx.Response | httpx.TransportError,
) -> tuple[httpx.Client, list[httpx.Request]]:
    """Клієнт, що віддає відповіді (або кидає мережеві помилки) по черзі.

    Другий елемент — список запитів, які дійшли до «сервера»: за ним
    рахують, скільки було спроб.
    """
    queue = list(steps)
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if not queue:
            raise AssertionError("клієнт зробив більше запитів, ніж очікувалось")
        step = queue.pop(0)
        if isinstance(step, httpx.TransportError):
            raise step
        return step

    return httpx.Client(base_url=BASE_URL, transport=httpx.MockTransport(handler)), calls


def listings(count: int, start: int) -> list[dict[str, Any]]:
    """Сирі записи оголошень: flat 0, flat 1, ..."""
    return [
        {"title": f"flat {i}", "company": "Оселя", "price": 10000 + i, "city": "Київ"}
        for i in range(start, start + count)
    ]


def pages_client(pages: list[Any]) -> tuple[httpx.Client, list[int]]:
    """Клієнт посторінкового API; другий елемент — номери запитаних сторінок."""
    seen: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        seen.append(page)
        return httpx.Response(200, json=pages[page - 1])

    return httpx.Client(base_url=BASE_URL, transport=httpx.MockTransport(handler)), seen


def capturing_transport() -> tuple[httpx.MockTransport, list[httpx.Request]]:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return ok()

    return httpx.MockTransport(handler), captured


# ─────────────────────────────────────────────── успіх і коди відповіді


def test_success_is_requested_exactly_once() -> None:
    client, calls = client_returning(ok())
    sleep = Recorder()

    response = get_with_retries(client, "/listings", STEADY, sleep=sleep)

    assert response.status_code == 200
    assert len(calls) == 1
    assert sleep.waits == []


def test_params_reach_the_server() -> None:
    client, calls = client_returning(ok())
    get_with_retries(
        client, "/listings", FAST, params={"page": 2, "per_page": 50}, sleep=Recorder()
    )
    assert calls[0].url.params["page"] == "2"
    assert calls[0].url.params["per_page"] == "50"


@pytest.mark.parametrize("code", [429, 500, 502, 503, 504])
def test_retryable_status_is_retried(code: int) -> None:
    client, calls = client_returning(status(code), ok())
    sleep = Recorder()

    response = get_with_retries(client, "/listings", STEADY, sleep=sleep)

    assert response.status_code == 200
    assert len(calls) == 2
    assert sleep.waits == [0.5]


def test_retryable_set_is_exactly_the_documented_one() -> None:
    assert frozenset({429, 500, 502, 503, 504}) == RETRYABLE_STATUS


@pytest.mark.parametrize("code", [400, 401, 403, 404, 422])
def test_client_error_is_not_retried(code: int) -> None:
    client, calls = client_returning(status(code))
    sleep = Recorder()

    with pytest.raises(SourceError, match=f"HTTP {code}"):
        get_with_retries(client, "/listings", STEADY, sleep=sleep)

    assert len(calls) == 1
    assert sleep.waits == []


def test_retries_are_exhausted() -> None:
    client, calls = client_returning(status(503), status(503), status(503))
    sleep = Recorder()

    with pytest.raises(SourceError, match="вичерпано 3 спроб"):
        get_with_retries(client, "/listings", STEADY, sleep=sleep)

    assert len(calls) == 3
    # Після останньої спроби чекати вже нічого.
    assert sleep.waits == [0.5, 1.0]


# ───────────────────────────────────────────────────── мережеві збої


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError("зʼєднання відхилено"),
        httpx.ReadTimeout("сервер мовчить"),
        httpx.RemoteProtocolError("зʼєднання обірвалося"),
    ],
)
def test_transport_error_is_retried(error: httpx.TransportError) -> None:
    client, calls = client_returning(error, ok())
    sleep = Recorder()

    response = get_with_retries(client, "/listings", STEADY, sleep=sleep)

    assert response.status_code == 200
    assert len(calls) == 2
    assert sleep.waits == [0.5]


def test_transport_error_is_kept_as_cause() -> None:
    last = httpx.ReadTimeout("третій таймаут")
    client, calls = client_returning(
        httpx.ConnectError("перший"), httpx.ConnectError("другий"), last
    )

    with pytest.raises(SourceError, match="вичерпано 3 спроб") as info:
        get_with_retries(client, "/listings", STEADY, sleep=Recorder())

    assert len(calls) == 3
    assert info.value.__cause__ is last


def test_transport_error_then_status_error() -> None:
    """Мережевий збій, а потім остаточна 404: повтор був, другого — ні."""
    client, calls = client_returning(httpx.ConnectError("збій"), status(404))
    with pytest.raises(SourceError, match="HTTP 404"):
        get_with_retries(client, "/listings", STEADY, sleep=Recorder())
    assert len(calls) == 2


# ─────────────────────────────────────────────────────────── витримка


def test_backoff_grows_exponentially() -> None:
    client, _ = client_returning(status(500), status(500), ok())
    sleep = Recorder()
    policy = RetryPolicy(attempts=4, backoff_base=0.5, backoff_max=8.0, jitter=0.0)

    get_with_retries(client, "/listings", policy, sleep=sleep)

    assert sleep.waits == [0.5, 1.0]


def test_backoff_is_capped() -> None:
    client, _ = client_returning(*[status(500)] * 6)
    sleep = Recorder()
    policy = RetryPolicy(attempts=6, backoff_base=0.5, backoff_max=3.0, jitter=0.0)

    with pytest.raises(SourceError):
        get_with_retries(client, "/listings", policy, sleep=sleep)

    assert sleep.waits == [0.5, 1.0, 2.0, 3.0, 3.0]


def test_jitter_stays_within_bounds() -> None:
    policy = RetryPolicy(backoff_base=1.0, backoff_max=8.0, jitter=0.25)
    for attempt, base in [(1, 1.0), (2, 2.0), (3, 4.0)]:
        for _ in range(50):
            assert base <= policy.delay(attempt) <= base + 0.25


@pytest.mark.parametrize(
    "kwargs",
    [
        {"attempts": 0},
        {"backoff_base": -1.0},
        {"backoff_base": 5.0, "backoff_max": 1.0},
        {"jitter": -0.1},
    ],
)
def test_policy_rejects_nonsense(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        RetryPolicy(**kwargs)


# ──────────────────────────────────────────────────────── Retry-After


def test_retry_after_seconds_wins_over_backoff() -> None:
    client, _ = client_returning(status(429, {"Retry-After": "7"}), ok())
    sleep = Recorder()

    get_with_retries(client, "/listings", STEADY, sleep=sleep)

    assert sleep.waits == [7.0]


def test_retry_after_date_wins_over_backoff() -> None:
    moment = datetime.now(timezone.utc) + timedelta(seconds=30)
    header = format_datetime(moment, usegmt=True)
    client, _ = client_returning(status(503, {"Retry-After": header}), ok())
    sleep = Recorder()

    get_with_retries(client, "/listings", STEADY, sleep=sleep)

    assert len(sleep.waits) == 1
    # Дата має точність до секунди, і поки тест іде, час минає.
    assert sleep.waits[0] == pytest.approx(30, abs=2)


@pytest.mark.parametrize(
    "headers, expected",
    [
        ({}, None),
        ({"Retry-After": "3"}, 3.0),
        ({"Retry-After": " 3 "}, 3.0),
        ({"Retry-After": "soon"}, None),
        ({"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}, 0.0),  # уже минула
    ],
)
def test_retry_after_parsing(headers: dict[str, str], expected: float | None) -> None:
    assert retry_after(status(429, headers)) == expected


def test_unparsable_retry_after_falls_back_to_backoff() -> None:
    client, _ = client_returning(status(429, {"Retry-After": "later"}), ok())
    sleep = Recorder()
    get_with_retries(client, "/listings", STEADY, sleep=sleep)
    assert sleep.waits == [0.5]


# ─────────────────────────────────────────────────────────── ApiSource


def test_reading_is_lazy() -> None:
    """Перша сторінка не має тягнути за собою решту."""
    client, seen = pages_client(
        [{"items": listings(2, 0)}, {"items": listings(2, 2)}, {"items": []}]
    )

    first = next(iter(ApiSource(client, policy=FAST).read()))

    assert first["title"] == "flat 0"
    assert len(seen) == 1


def test_reads_all_pages_until_empty_one() -> None:
    client, seen = pages_client(
        [{"items": listings(2, 0)}, {"items": listings(2, 2)}, {"items": []}]
    )

    rows = list(ApiSource(client, policy=FAST, per_page=2).read())

    assert [r["title"] for r in rows] == ["flat 0", "flat 1", "flat 2", "flat 3"]
    assert seen == [1, 2, 3]


def test_short_page_is_not_treated_as_last() -> None:
    """Сервер міг урізати per_page до свого максимуму — читаємо далі."""
    client, seen = pages_client(
        [{"items": listings(2, 0)}, {"items": listings(1, 2)}, {"items": []}]
    )

    rows = list(ApiSource(client, policy=FAST, per_page=100).read())

    assert len(rows) == 3
    assert seen == [1, 2, 3]


def test_plain_list_payload_is_accepted() -> None:
    client, _ = pages_client([listings(2, 0), []])
    rows = list(ApiSource(client, policy=FAST).read())
    assert [r["title"] for r in rows] == ["flat 0", "flat 1"]


@pytest.mark.parametrize(
    "payload",
    [
        {"data": []},
        {"items": "не список"},
        "просто рядок",
        42,
    ],
)
def test_unexpected_payload_is_an_error(payload: Any) -> None:
    client, _ = pages_client([payload])
    with pytest.raises(SourceError, match="неочікувана структура"):
        list(ApiSource(client, policy=FAST).read())


def test_non_json_body_is_an_error() -> None:
    client, _ = client_returning(httpx.Response(200, content=b"{'not': json"))
    with pytest.raises(SourceError, match="не є JSON"):
        list(ApiSource(client, policy=FAST).read())


def test_source_retries_a_failed_page() -> None:
    client, calls = client_returning(
        ok({"items": listings(2, 0)}),
        status(500),
        ok({"items": listings(1, 2)}),
        ok({"items": []}),
    )
    sleep = Recorder()

    rows = list(ApiSource(client, policy=STEADY, sleep=sleep).read())

    assert len(rows) == 3
    assert [c.url.params["page"] for c in calls] == ["1", "2", "2", "3"]
    assert sleep.waits == [0.5]


def test_source_has_a_name() -> None:
    client, _ = client_returning()
    assert ApiSource(client, name="rentals-api").name == "rentals-api"


# ──────────────────────────────────────────────────────── токен доступу


@pytest.mark.parametrize("wrap", [str, SecretStr])
def test_token_is_sent_as_bearer(wrap: Callable[[str], str | SecretStr]) -> None:
    transport, captured = capturing_transport()
    with make_client(BASE_URL, wrap("s3cr3t-token"), transport=transport) as c:
        c.get("/listings")
    assert captured[0].headers["Authorization"] == "Bearer s3cr3t-token"


@pytest.mark.parametrize("token", [None, ""])
def test_no_token_no_header(token: str | None) -> None:
    transport, captured = capturing_transport()
    with make_client(BASE_URL, token, transport=transport) as client:
        client.get("/listings")
    assert "Authorization" not in captured[0].headers


def test_client_uses_base_url_and_timeout() -> None:
    transport, captured = capturing_transport()
    with make_client(BASE_URL, None, timeout=3.0, transport=transport) as c:
        c.get("/listings")
        assert c.timeout.read == 3.0
    assert str(captured[0].url) == f"{BASE_URL}/listings"


@pytest.mark.parametrize(
    "token, shown",
    [
        (None, "не задано"),
        ("", "не задано"),
        ("short", "****"),
        ("sk-1234567890abcd", "****abcd"),
        (SecretStr("sk-1234567890abcd"), "****abcd"),
    ],
)
def test_mask_never_shows_whole_token(token: str | SecretStr | None, shown: str) -> None:
    assert mask(token) == shown
