"""Крок 7: скільки важить сторінка GET /listings при різних limit.

Перед запуском API має працювати:
    uvicorn onelease.api.app:app

Запуск:
    python scripts/measure_rest.py
    python scripts/measure_rest.py --base-url http://127.0.0.1:8000 --repeat 50

Для кожного limit скрипт робить кілька запитів одним клієнтом і друкує
таблицю в Markdown: розмір тіла, байтів на запис і середній час.
"""

from __future__ import annotations

import argparse
import time

import httpx

LIMITS = (20, 100)


def measure(client: httpx.Client, limit: int, repeat: int) -> str:
    # Прогрів; заодно response точно існує, навіть якщо repeat == 0.
    response = client.get("/listings", params={"limit": limit})
    response.raise_for_status()
    started = time.perf_counter()
    for _ in range(repeat):
        response = client.get("/listings", params={"limit": limit})
        response.raise_for_status()
    average_ms = (time.perf_counter() - started) / repeat * 1000

    size = len(response.content)
    items = len(response.json()["items"])
    per_item = size / items if items else 0
    return (
        f"| {limit} | {items} | {size:,} Б ({size / 1024:.1f} КБ) "
        f"| {per_item:.0f} Б | {average_ms:.1f} мс |"
    ).replace(",", " ")


def main() -> None:
    parser = argparse.ArgumentParser(description="Розмір сторінки REST API")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument(
        "--repeat", type=int, default=50, help="скільки запитів на кожне значення limit"
    )
    args = parser.parse_args()

    print("| limit | Записів | Розмір тіла | На запис | Час відповіді |")
    print("|---:|---:|---:|---:|---:|")
    with httpx.Client(base_url=args.base_url) as client:
        for limit in LIMITS:
            print(measure(client, limit, args.repeat))


if __name__ == "__main__":
    main()
