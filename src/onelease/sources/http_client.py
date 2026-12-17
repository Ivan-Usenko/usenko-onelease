"""HTTP-клієнт із повторними спробами для джерел даних onelease.

Мережа ненадійна: зʼєднання обривається, сервер тимчасово віддає 500,
а сервіс з обмеженням частоти відповідає 429. Ці випадки варто
повторити з витримкою. Решта помилок (404, 400) остаточні: повтор
нічого не змінить, тому про них повідомляють одразу.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx
from pydantic import SecretStr

from ..errors import SourceError

DEFAULT_TIMEOUT = 10.0

# Коди, після яких повтор має сенс: обмеження частоти й тимчасові збої
# сервера. 501 Not Implemented сюди не входить — він не минає з часом.
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Скільки разів пробувати й скільки чекати між спробами.

    Витримка росте експоненційно: backoff_base, × 2, × 4, … — але не
    більше за backoff_max. Поверх неї додається випадковий «розкид»
    від 0 до jitter секунд, щоб клієнти, які впали одночасно, не
    поверталися теж одночасно. У тестах jitter=0.0 робить витримку
    передбачуваною.
    """

    attempts: int = 3
    backoff_base: float = 0.5
    backoff_max: float = 10.0
    jitter: float = 0.1

    def __post_init__(self) -> None:
        if self.attempts < 1:
            raise ValueError("attempts must be at least 1")
        if self.backoff_base < 0:
            raise ValueError("backoff_base must not be negative")
        if self.backoff_max < self.backoff_base:
            raise ValueError("backoff_max must not be less than backoff_base")
        if self.jitter < 0:
            raise ValueError("jitter must not be negative")

    def delay(self, attempt: int) -> float:
        """Витримка після спроби номер `attempt` (рахуючи з 1)."""
        base: float = min(self.backoff_base * 2 ** (attempt - 1), self.backoff_max)
        if self.jitter:
            base += random.uniform(0, self.jitter)
        return base


def retry_after(response: httpx.Response) -> float | None:
    """Скільки секунд просить зачекати сервер у заголовку Retry-After.

    Заголовок буває у двох формах: число секунд («1») або дата HTTP
    («Wed, 21 Oct 2026 07:28:00 GMT»). None означає, що заголовка
    немає або його не вдалося розібрати — тоді діє власна політика.
    """
    # Явні анотації: залежно від версії httpx заголовки типізовано як Any,
    # і без них mypy --strict скаржиться на no-any-return.
    raw: str | None = response.headers.get("Retry-After")
    if raw is None:
        return None
    value: str = raw.strip()

    if value.isdigit():
        return float(value)

    try:
        moment: datetime = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    seconds: float = (moment - datetime.now(UTC)).total_seconds()
    return max(0.0, seconds)


def get_with_retries(
    client: httpx.Client,
    url: str,
    policy: RetryPolicy,
    params: Mapping[str, str | int] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> httpx.Response:
    """GET-запит із повторами за політикою `policy`.

    Три випадки на кожній спробі:
    * мережевий збій (httpx.TransportError) — повторити після витримки;
    * відповідь із RETRYABLE_STATUS — повторити, поважаючи Retry-After;
    * будь-яка інша відповідь — остаточна: успіх повертається,
      помилка перетворюється на SourceError без повторів.

    Параметр `sleep` дає змогу тестам перевірити витримку, не чекаючи.
    """
    last_error: Exception | None = None
    for attempt in range(1, policy.attempts + 1):
        try:
            response = client.get(url, params=params)
        except httpx.TransportError as exc:
            last_error = exc
            if attempt == policy.attempts:
                break
            sleep(policy.delay(attempt))
            continue

        if response.status_code not in RETRYABLE_STATUS:
            if response.is_error:
                raise SourceError(f"{url} -> HTTP {response.status_code}")
            return response

        if attempt == policy.attempts:
            break
        sleep(retry_after(response) or policy.delay(attempt))

    raise SourceError(f"{url}: вичерпано {policy.attempts} спроб") from last_error


def make_client(
    base_url: str,
    token: str | SecretStr | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    transport: httpx.BaseTransport | None = None,
) -> httpx.Client:
    """Клієнт для API: базова адреса, таймаут і, якщо є, токен доступу.

    Таймаут задано явно: без нього завислий сервер тримав би програму
    без кінця, і повторні спроби так і не почалися б.
    Параметр `transport` потрібен тестам: туди передають MockTransport.
    """
    headers = {"Accept": "application/json"}
    secret = token.get_secret_value() if isinstance(token, SecretStr) else token
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
    return httpx.Client(base_url=base_url, headers=headers, timeout=timeout, transport=transport)


def mask(token: str | SecretStr | None) -> str:
    """Токен для журналу: лише останні чотири символи, решту приховано."""
    secret = token.get_secret_value() if isinstance(token, SecretStr) else token
    if not secret:
        return "не задано"
    if len(secret) <= 8:
        return "****"
    return f"****{secret[-4:]}"
