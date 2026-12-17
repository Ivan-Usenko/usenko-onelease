"""Джерело оголошень із HTTP API з посторінковою видачею.

ApiSource задовольняє протокол Source: має атрибут `name` і метод `read`,
який віддає сирі словники. Перевіряти й перетворювати їх — справа
моделі межі RentalListingIn, а не джерела: джерело лише доставляє дані.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx

from ..errors import SourceError
from .http_client import RetryPolicy, get_with_retries


class ApiSource:
    """Читає сторінки `path` одну за одною, доки сервер не віддасть порожню.

    Клієнт передають ззовні: так його можна налаштувати (base_url,
    таймаут) і замінити в тестах, а одне зʼєднання слугує всім сторінкам.
    Параметр `sleep` передається в get_with_retries, щоб тести не чекали.
    """

    def __init__(
        self,
        client: httpx.Client,
        path: str = "/listings",
        *,
        name: str = "api",
        policy: RetryPolicy | None = None,
        per_page: int = 100,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if per_page < 1:
            raise ValueError("per_page must be positive")
        self.name = name
        self._client = client
        self._path = path
        self._policy = policy or RetryPolicy()
        self._per_page = per_page
        self._sleep = sleep

    def read(self) -> Iterator[dict[str, Any]]:
        """Віддає записи всіх сторінок по одному, у порядку сервера.

        Читання ліниве: наступну сторінку запитують лише тоді, коли
        споживач забрав усі записи попередньої.
        """
        page = 1
        while True:
            response = get_with_retries(
                self._client,
                self._path,
                self._policy,
                params={"page": page, "per_page": self._per_page},
                sleep=self._sleep,
            )
            items = self._items(self._decode(response))
            # Кінець — лише порожня сторінка. Зупинятися на неповній
            # небезпечно: сервер може мовчки зменшити per_page до свого
            # максимуму, і тоді решта сторінок загубилася б.
            if not items:
                return
            yield from items
            page += 1

    def _decode(self, response: httpx.Response) -> Any:
        """Тіло відповіді як JSON; код 200 ще не гарантує, що це JSON."""
        try:
            return response.json()
        except json.JSONDecodeError as exc:
            raise SourceError(f"{self._path}: відповідь не є JSON") from exc

    def _items(self, payload: Any) -> list[dict[str, Any]]:
        """Список записів із відповіді: сам список або об'єкт зі списком."""
        if isinstance(payload, list):
            items: list[dict[str, Any]] = payload
            return items
        if isinstance(payload, dict) and isinstance(payload.get("items"), list):
            items = payload["items"]
            return items
        raise SourceError(f"{self._path}: неочікувана структура відповіді")
