"""Асинхронне джерело: читає сторінки API паралельно, під семафором.

Назовні AsyncApiSource — звичайне джерело з `name` і `read`, тож конвеєр,
сховище й домен лишаються синхронними й нічого не знають про asyncio.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import httpx

from ..errors import SourceError
from .async_client import DEFAULT_CONCURRENCY, Sleeper, aget_with_retries
from .http_client import RetryPolicy

logger = logging.getLogger(__name__)

DEFAULT_PAGE_SIZE = 100

# Запобіжник: total із чужого сервера — теж вхідні дані, і вірити йому
# наосліп не можна. Помилкове total=10**9 не має породити мільйон задач.
MAX_PAGES = 1000


@dataclass(frozen=True, slots=True)
class PageData:
    """Одна сторінка відповіді: записи й загальна кількість, якщо сервер її дав."""

    items: list[dict[str, Any]]
    total: int | None


class AsyncApiSource:
    """Читає першу сторінку, з неї бере total, решту сторінок — паралельно.

    Клієнт передають ззовні (make_async_client), а його пул зʼєднань має
    бути узгоджений із `concurrency`.
    """

    def __init__(
        self,
        client: httpx.AsyncClient,
        path: str = "/listings",
        *,
        name: str = "async-api",
        policy: RetryPolicy | None = None,
        page_size: int = DEFAULT_PAGE_SIZE,
        concurrency: int = DEFAULT_CONCURRENCY,
        sleep: Sleeper = asyncio.sleep,
    ) -> None:
        if page_size < 1:
            raise ValueError("page_size must be positive")
        if concurrency < 1:
            raise ValueError("concurrency must be positive")
        self.name = name
        self._client = client
        self._path = path
        self._policy = policy or RetryPolicy()
        self._page_size = page_size
        self._concurrency = concurrency
        self._sleep = sleep

    # ------------------------------------------------- синхронний фасад

    def read(self) -> Iterator[dict[str, Any]]:
        """Міст у синхронний світ: конвеєр не знає про асинхронність.

        Ціна мосту — втрата лінивості: asyncio.run завершиться лише тоді,
        коли зберуться всі сторінки. Викликати read можна з синхронного
        коду, але не з корутини: всередині запущеного циклу asyncio.run
        кидає RuntimeError.
        """
        yield from asyncio.run(self._collect())

    async def _collect(self) -> list[dict[str, Any]]:
        """Збирає все й закриває клієнт у тому самому циклі подій."""
        async with self._client:
            return await self.fetch_all()

    # -------------------------------------------------- асинхронне ядро

    async def fetch_all(self) -> list[dict[str, Any]]:
        """Збирає всі сторінки; повертає записи в порядку сторінок."""
        first = await self._fetch_page(1)
        if not first.items:
            return []

        pages = self._page_count(first)
        if pages <= 1:
            return first.items

        semaphore = asyncio.Semaphore(self._concurrency)

        async def one(number: int) -> list[dict[str, Any]]:
            async with semaphore:  # не більше N запитів одночасно
                return (await self._fetch_page(number)).items

        logger.info("сторінок: %d, одночасних запитів: %d", pages, self._concurrency)
        # Помилка на будь-якій сторінці зупиняє весь збір: половина
        # сторінок гірша за чесну відмову.
        rest = await asyncio.gather(*(one(n) for n in range(2, pages + 1)))

        items = list(first.items)
        for page_items in rest:  # порядок gather збігається з порядком задач
            items.extend(page_items)
        return items

    def _page_count(self, first: PageData) -> int:
        """Скільки сторінок читати, за total з першої сторінки."""
        if first.total is None:
            # Неповна перша сторінка очевидно єдина — total не потрібен.
            if len(first.items) < self._page_size:
                return 1
            raise SourceError(
                f"{self._path}: сервер не повідомляє total, " "паралельне читання неможливе"
            )
        pages = math.ceil(first.total / self._page_size)
        if pages > MAX_PAGES:
            raise SourceError(
                f"{self._path}: total={first.total} дає {pages} сторінок, "
                f"більше за межу {MAX_PAGES}"
            )
        return pages

    async def _fetch_page(self, number: int) -> PageData:
        response = await aget_with_retries(
            self._client,
            self._path,
            self._policy,
            params={"page": number, "per_page": self._page_size},
            sleep=self._sleep,
        )
        return self._parse(self._decode(response))

    def _decode(self, response: httpx.Response) -> Any:
        """Тіло відповіді як JSON; код 200 ще не гарантує, що це JSON."""
        try:
            return response.json()
        except json.JSONDecodeError as exc:
            raise SourceError(f"{self._path}: відповідь не є JSON") from exc

    def _parse(self, payload: Any) -> PageData:
        """Записи сторінки й total: сам список або обʼєкт зі списком."""
        if isinstance(payload, list):
            items: list[dict[str, Any]] = payload
            return PageData(items=items, total=None)
        if isinstance(payload, dict) and isinstance(payload.get("items"), list):
            total = payload.get("total")
            if total is not None and (not isinstance(total, int) or total < 0):
                raise SourceError(f"{self._path}: некоректне total: {total!r}")
            return PageData(items=payload["items"], total=total)
        raise SourceError(f"{self._path}: неочікувана структура відповіді")
