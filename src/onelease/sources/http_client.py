"""HTTP-клієнт із повторними спробами для джерел даних onelease.

Мережа ненадійна: зʼєднання обривається, сервер тимчасово віддає 500,
а сервіс з обмеженням частоти відповідає 429. Ці випадки варто
повторити з витримкою. Решта помилок (404, 400) остаточні: повтор
нічого не змінить, тому про них повідомляють одразу.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from onelease.errors import SourceError

import httpx

# Коди, після яких повтор має сенс: обмеження частоти й тимчасові збої
# сервера. 501 Not Implemented сюди не входить — він не минає з часом.
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Скільки разів пробувати й скільки чекати між спробами.

    Витримка росте експоненційно: base_delay, base_delay × factor,
    base_delay × factor², … — але не більше за max_delay.
    """

    attempts: int = 3
    base_delay: float = 0.5
    factor: float = 2.0
    max_delay: float = 10.0

    def __post_init__(self) -> None:
        if self.attempts < 1:
            raise ValueError("attempts must be at least 1")
        if self.base_delay < 0:
            raise ValueError("base_delay must not be negative")
        if self.factor < 1:
            raise ValueError("factor must be at least 1")
        if self.max_delay < self.base_delay:
            raise ValueError("max_delay must not be less than base_delay")

    def delay(self, attempt: int) -> float:
        """Витримка після спроби номер `attempt` (рахуючи з 1)."""
        return min(self.base_delay * self.factor ** (attempt - 1), self.max_delay)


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
        moment = moment.replace(tzinfo=timezone.utc)
    seconds: float = (moment - datetime.now(timezone.utc)).total_seconds()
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
