"""Крок 6: вимірювання клієнта на підставному сервері.

Перед запуском сервер має працювати в окремому вікні термінала:
    python scripts/fake_api.py --port 8099

Запуск:
    python scripts/measure.py
    python scripts/measure.py --base-url http://127.0.0.1:8099 --timeout 2

Для кожного сценарію скрипт обнуляє лічильники (/reset), виконує запит,
а потім бере з /stats, скільки звернень отримав сервер. Друкує дві
таблиці в Markdown — їх можна просто вставити в API.md.
"""

from __future__ import annotations

import argparse
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from onelease.errors import SourceError
from onelease.sources.api import ApiSource
from onelease.sources.http_client import RetryPolicy, get_with_retries


@dataclass
class Row:
    scenario: str
    requests: int
    seconds: float
    result: str


def stats(base_url: str) -> dict[str, Any]:
    with httpx.Client(base_url=base_url) as service:
        data: dict[str, Any] = service.get("/stats").json()
        return data


def reset(base_url: str) -> None:
    with httpx.Client(base_url=base_url) as service:
        service.get("/reset")


def measure(base_url: str, scenario: str, path: str, action: Callable[[], str]) -> Row:
    """Виконує сценарій і рахує звернення до `path` за лічильником сервера."""
    reset(base_url)
    started = time.perf_counter()
    try:
        result = action()
    except SourceError as exc:
        cause = exc.__cause__
        result = f"SourceError ← {type(cause).__name__}" if cause else "SourceError без повторів"
    seconds = time.perf_counter() - started
    requests = int(stats(base_url)["routes"].get(path, 0))
    return Row(scenario, requests, seconds, result)


def scenarios(base_url: str, policy: RetryPolicy, timeout: float) -> list[Row]:
    client = httpx.Client(base_url=base_url, timeout=timeout)
    rows: list[Row] = []

    def read_all() -> str:
        items = list(ApiSource(client, policy=policy, per_page=100).read())
        return f"{len(items)} записів: 3 сторінки + порожня"

    def flaky() -> str:
        get_with_retries(client, "/flaky", policy)
        return "успіх після двох повторів"

    def throttled() -> str:
        get_with_retries(client, "/throttled", policy)
        return "чекали 1 с (Retry-After), а не 0,5 с"

    def missing() -> str:
        list(ApiSource(client, "/missing", policy=policy).read())
        return "несподівано без помилки"

    def slow() -> str:
        get_with_retries(client, "/slow", policy)
        return "несподівано без помилки"

    def broken() -> str:
        list(ApiSource(client, "/broken", policy=policy).read())
        return "несподівано без помилки"

    with client:
        rows.append(measure(base_url, "250 оголошень, сторінки по 100", "/listings", read_all))
        rows.append(measure(base_url, "500, 500, потім 200", "/flaky", flaky))
        rows.append(measure(base_url, "429 з Retry-After: 1", "/throttled", throttled))
        rows.append(measure(base_url, "404", "/missing", missing))
        rows.append(measure(base_url, "читання довше за таймаут", "/slow", slow))
        rows.append(measure(base_url, "200 з битим JSON", "/broken", broken))
    return rows


def client_cost(base_url: str, count: int) -> list[Row]:
    """Другий дослід: один клієнт на всі запити проти нового щоразу."""
    params = {"page": 1, "per_page": 1}
    rows: list[Row] = []

    reset(base_url)
    started = time.perf_counter()
    with httpx.Client(base_url=base_url) as client:
        for _ in range(count):
            client.get("/listings", params=params)
    seconds = time.perf_counter() - started
    data = stats(base_url)
    rows.append(
        Row(
            "один клієнт на всі запити",
            data["requests"],
            seconds,
            f"зʼєднань: {data['connections']}",
        )
    )

    reset(base_url)
    started = time.perf_counter()
    for _ in range(count):
        with httpx.Client(base_url=base_url) as client:
            client.get("/listings", params=params)
    seconds = time.perf_counter() - started
    data = stats(base_url)
    rows.append(
        Row("новий клієнт щоразу", data["requests"], seconds, f"зʼєднань: {data['connections']}")
    )
    return rows


def table(rows: list[Row]) -> str:
    lines = ["| Сценарій | Запитів | Час | Результат |", "|---|---:|---:|---|"]
    for row in rows:
        seconds = f"{row.seconds:.2f}".replace(".", ",")
        lines.append(f"| {row.scenario} | {row.requests} | {seconds} с " f"| {row.result} |")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Вимірювання клієнта API")
    parser.add_argument("--base-url", default="http://127.0.0.1:8099")
    parser.add_argument(
        "--timeout", type=float, default=2.0, help="таймаут клієнта, с (менший за затримку /slow)"
    )
    parser.add_argument(
        "--count", type=int, default=200, help="скільки запитів у досліді «ціна клієнта»"
    )
    args = parser.parse_args()

    policy = RetryPolicy()  # attempts=3, 0,5 → 1,0 с, jitter до 0,1 с
    print(table(scenarios(args.base_url, policy, args.timeout)))
    print()
    print(table(client_cost(args.base_url, args.count)))


if __name__ == "__main__":
    main()
