"""

Перед запуском сервер має працювати в окремому вікні термінала:
    python scripts/fake_api.py --port 8099 --total 2000 --latency 0.1 --quiet

Запуск:
    python scripts/measure_async.py
    python scripts/measure_async.py --limits 2 5 10 20 --latency 0.1

Друкує три таблиці в Markdown: прискорення для кількох значень семафора,
порівняння з теорією і дослід із процесорним завданням.
"""

from __future__ import annotations

import argparse
import asyncio
import math
import time
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from functools import partial
from typing import Any

import httpx

from onelease.sources.api import ApiSource
from onelease.sources.async_api import AsyncApiSource
from onelease.sources.async_client import make_async_client

PAGE_SIZE = 100


@dataclass
class Run:
    label: str
    limit: int | None
    seconds: float
    connections: int
    records: list[dict[str, Any]]


def server_stats(base_url: str, reset: bool = False) -> dict[str, Any]:
    with httpx.Client(base_url=base_url) as service:
        if reset:
            service.get("/reset")
            return {}
        data: dict[str, Any] = service.get("/stats").json()
        return data


def timed(
    base_url: str, label: str, limit: int | None, read: Callable[[], list[dict[str, Any]]]
) -> Run:
    server_stats(base_url, reset=True)
    started = time.perf_counter()
    records = read()
    seconds = time.perf_counter() - started
    connections = int(server_stats(base_url)["connections"])
    return Run(label, limit, seconds, connections, records)


def sequential(base_url: str) -> list[dict[str, Any]]:
    with httpx.Client(base_url=base_url) as client:
        return list(ApiSource(client, per_page=PAGE_SIZE).read())


def parallel(base_url: str, limit: int) -> list[dict[str, Any]]:
    client = make_async_client(base_url, concurrency=limit)
    return list(AsyncApiSource(client, page_size=PAGE_SIZE, concurrency=limit).read())


def fmt(seconds: float) -> str:
    return f"{seconds:.2f}".replace(".", ",") + " с"


def speedup(base: float, value: float) -> str:
    return f"×{base / value:.1f}".replace(".", ",")


# ─────────────────────────────────────────────── процесорне завдання


def cpu_work() -> int:
    return sum(i * i for i in range(3_000_000))


async def in_threads(count: int) -> None:
    await asyncio.gather(*(asyncio.to_thread(cpu_work) for _ in range(count)))


def in_processes(count: int) -> None:
    with ProcessPoolExecutor(max_workers=count) as pool:
        list(pool.map(_call_cpu_work, range(count)))


def _call_cpu_work(_: int) -> int:
    return cpu_work()


def cpu_experiment(count: int = 4) -> list[tuple[str, float]]:
    started = time.perf_counter()
    for _ in range(count):
        cpu_work()
    serial = time.perf_counter() - started

    started = time.perf_counter()
    asyncio.run(in_threads(count))
    threads = time.perf_counter() - started

    started = time.perf_counter()
    in_processes(count)
    processes = time.perf_counter() - started

    return [
        (f"{count} обчислення поспіль", serial),
        (f"{count} у потоках (asyncio.to_thread)", threads),
        (f"{count} у процесах (ProcessPoolExecutor)", processes),
    ]


# ─────────────────────────────────────────────────────────── вивід


def main() -> None:
    parser = argparse.ArgumentParser(description="Прискорення асинхронного збирача")
    parser.add_argument("--base-url", default="http://127.0.0.1:8099")
    parser.add_argument("--limits", type=int, nargs="+", default=[2, 5, 10, 20])
    parser.add_argument(
        "--latency",
        type=float,
        default=0.1,
        help="затримка, з якою запущено сервер, с (для теорії)",
    )
    args = parser.parse_args()

    base = timed(args.base_url, "послідовно", None, lambda: sequential(args.base_url))
    runs = [
        timed(args.base_url, f"семафор {n}", n, partial(parallel, args.base_url, n))
        for n in args.limits
    ]

    for run in runs:
        assert run.records == base.records, f"{run.label}: записи розійшлися"
    pages = math.ceil(len(base.records) / PAGE_SIZE)

    print(
        f"Записів: {len(base.records)}, сторінок: {pages}; "
        "результат кожного способу збігся з послідовним до останнього запису.\n"
    )
    print("| Спосіб | Час | Прискорення | З'єднань |")
    print("|---|---:|---:|---:|")
    print(f"| {base.label} | {fmt(base.seconds)} | – | {base.connections} |")
    for run in runs:
        print(
            f"| {run.label} | {fmt(run.seconds)} | "
            f"{speedup(base.seconds, run.seconds)} | {run.connections} |"
        )

    print("\n| Семафор | Хвиль | У теорії | Насправді | Накладні витрати |")
    print("|---:|---:|---:|---:|---:|")
    for run in runs:
        assert run.limit is not None
        waves = math.ceil(pages / run.limit)
        theory = waves * args.latency
        print(
            f"| {run.limit} | {waves} | {fmt(theory)} | {fmt(run.seconds)} "
            f"| {fmt(run.seconds - theory)} |"
        )

    print("\n| Спосіб | Час | Прискорення |")
    print("|---|---:|---:|")
    results = cpu_experiment()
    serial = results[0][1]
    for index, (label, seconds) in enumerate(results):
        ratio = "–" if index == 0 else f"×{serial / seconds:.2f}".replace(".", ",")
        print(f"| {label} | {fmt(seconds)} | {ratio} |")


if __name__ == "__main__":
    main()
