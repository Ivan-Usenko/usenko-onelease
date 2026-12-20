"""Асинхронний HTTP-клієнт із повторними спробами.

Від синхронного get_with_retries він відрізняється рівно двома речами:
`await` перед запитом і asyncio.sleep замість time.sleep. Усе інше —
які відповіді повторювати, витримка, Retry-After — описане один раз
у http_client і звідти імпортується, а не копіюється.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping

import httpx
from pydantic import SecretStr

from ..errors import SourceError
from .http_client import DEFAULT_TIMEOUT, RETRYABLE_STATUS, RetryPolicy, retry_after

# Асинхронна пауза. За замовчуванням asyncio.sleep: на відміну від
# time.sleep, вона віддає керування циклу подій, і пауза однієї задачі
# не зупиняє решту. Тести підставляють сюди функцію, що не чекає.
Sleeper = Callable[[float], Awaitable[None]]

DEFAULT_CONCURRENCY = 10


async def aget_with_retries(
    client: httpx.AsyncClient,
    url: str,
    policy: RetryPolicy,
    params: Mapping[str, str | int] | None = None,
    sleep: Sleeper = asyncio.sleep,
) -> httpx.Response:
    """GET-запит із повторами за політикою `policy` — асинхронна версія.

    Три випадки на кожній спробі, як і в синхронному клієнті:
    * мережевий збій (httpx.TransportError) — повторити після витримки;
    * відповідь із RETRYABLE_STATUS — повторити, поважаючи Retry-After;
    * будь-яка інша відповідь — остаточна: успіх повертається,
      помилка перетворюється на SourceError без повторів.
    """
    last_error: Exception | None = None
    for attempt in range(1, policy.attempts + 1):
        try:
            response = await client.get(url, params=params)
        except httpx.TransportError as exc:
            last_error = exc
            if attempt == policy.attempts:
                break
            await sleep(policy.delay(attempt))
            continue

        if response.status_code not in RETRYABLE_STATUS:
            if response.is_error:
                raise SourceError(f"{url} -> HTTP {response.status_code}")
            return response

        if attempt == policy.attempts:
            break
        await sleep(retry_after(response) or policy.delay(attempt))

    raise SourceError(f"{url}: вичерпано {policy.attempts} спроб") from last_error


def make_async_client(
    base_url: str,
    token: str | SecretStr | None = None,
    concurrency: int = DEFAULT_CONCURRENCY,
    timeout: float = DEFAULT_TIMEOUT,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    """Асинхронний клієнт, пул зʼєднань якого узгоджено з семафором.

    Зʼєднань у пулі рівно стільки, скільки дозволів у семафорі джерела:
    менше — запити чекали б на вільне зʼєднання, більше — створювалися б
    зайві. Параметр `transport` потрібен тестам: туди передають MockTransport.
    """
    if concurrency < 1:
        raise ValueError("concurrency must be positive")

    headers = {"Accept": "application/json"}
    secret = token.get_secret_value() if isinstance(token, SecretStr) else token
    if secret:
        headers["Authorization"] = f"Bearer {secret}"

    limits = httpx.Limits(
        max_connections=concurrency,
        max_keepalive_connections=concurrency,
    )
    return httpx.AsyncClient(
        base_url=base_url,
        headers=headers,
        timeout=timeout,
        limits=limits,
        transport=transport,
    )
