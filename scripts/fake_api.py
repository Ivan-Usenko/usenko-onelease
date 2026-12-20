"""Підставний API для заняття № 10 — оголошення про оренду нерухомості.

Розробляти інтеграцію, «стукаючи» в чужий сервіс, незручно й нечемно:
ви не керуєте його відповідями й швидко впираєтесь в обмеження частоти.
Цей сервер уміє відтворювати потрібні ситуації на вимогу.

Маршрути:
    /listings?page=1&per_page=100    нормальна посторінкова видача, 250 записів
    /flaky                           500, 500, далі 200
    /throttled                       429 з заголовком Retry-After: 1, далі 200
    /missing                         завжди 404
    /slow                            відповідає через 5 секунд
    /broken                          200 з тілом, яке не є JSON
    /stats                           скільки запитів і зʼєднань отримав сервер
    /reset                           обнулити лічильники, не перезапускаючи сервер

Кожен запис має рівно чотири поля класу `RentalListing`:
    {"title": str, "company": str, "price": int | None, "city": str}
тому його можна передати напряму: RentalListing(**item).

Запуск:
    python scripts/fake_api.py --port 8099
    python scripts/fake_api.py --port 8099 --total 2000 --latency 0.1

Ключ --latency затримує кожну відповідь імітованого API (крім /stats і
/reset): асинхронність видно лише там, де є що чекати.

Жодних залежностей: усе зі стандартної бібліотеки. Сервер запускають в
окремому вікні термінала й лишають працювати на весь час заняття.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlparse

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8099
DEFAULT_COUNT = 250
DEFAULT_SLOW = 5.0
DEFAULT_LATENCY = 0.0
# Черга очікування зʼєднань. У ThreadingHTTPServer за замовчуванням лише 5:
# для дослідів із паралельністю сервер став би вузьким місцем.
REQUEST_QUEUE_SIZE = 128
DEFAULT_PER_PAGE = 100
MAX_PER_PAGE = 1000

# Має збігатися з ELITE_REAL_ESTATE_PRICE_THRESHOLD у моделі RentalListing.
ELITE_REAL_ESTATE_PRICE_THRESHOLD = 30000

# Маршрути, які обслуговують саму демонстрацію, а не імітують API.
# До лічильників вони не потрапляють, інакше /stats рахував би сам себе.
SERVICE_PATHS = frozenset({"/stats", "/reset"})

# ─────────────────────────────────────────────────────────── дані

PROPERTY_KINDS = [
    "кімната",
    "студія",
    "1-кімнатна квартира",
    "2-кімнатна квартира",
    "3-кімнатна квартира",
    "апартаменти",
    "таунхаус",
    "будинок",
    "пентхаус",
    "лофт",
]

# Клас житла визначає ціновий діапазон (грн на місяць).
# «преміум» завжди не дешевший за поріг елітної нерухомості,
# решта — завжди дешевші, тож межа між класами чітка.
PRICE_RANGES: dict[str, tuple[int, int]] = {
    "економ": (5000, 12000),
    "комфорт": (12000, 25000),
    "преміум": (ELITE_REAL_ESTATE_PRICE_THRESHOLD, 90000),
}
LEVELS = list(PRICE_RANGES)


def _titles() -> list[tuple[str, str]]:
    """Тридцять назв оголошень: десять типів × три класи.

    Повертає пари (назва, клас): клас потрібен, щоб підібрати ціну.
    """
    return [(f"{kind}, {level}", level) for kind in PROPERTY_KINDS for level in LEVELS]


COMPANIES = [
    "Оселя",
    "Домівка",
    "Ключ",
    "Метраж",
    "Квадрат",
    "Новосілля",
    "Затишок",
    "Кварта",
    "Горизонт",
    "Фасад",
    "Дах над головою",
    "Резиденс Груп",
]

# Розподіл за містами задано явно, а не випадково: у методичних
# вказівках наведено конкретні числа, і вони мають збігатися в кожного.
CITY_PLAN: list[tuple[str, int]] = [
    ("Дніпро", 57),
    ("Київ", 53),
    ("Львів", 47),
    ("Харків", 38),
    ("Одеса", 30),
    ("Вінниця", 15),
    ("Івано-Франківськ", 10),
]


def _price(index: int, level: str) -> int | None:
    """Детермінована ціна без модуля random.

    Кожен сьомий запис — «ціна за домовленістю» (None).
    Ціни округлено до сотні: так виглядають справжні оголошення.
    """
    if index % 7 == 6:
        return None
    low, high = PRICE_RANGES[level]
    offset = (index * 7919) % (high - low)
    return low + offset // 100 * 100


def build_listings(count: int = DEFAULT_COUNT) -> list[dict[str, Any]]:
    """Готує набір оголошень.

    Набір детермінований: той самий `count` завжди дає ті самі записи,
    тому числа в методичці збігаються в усіх студентів. Пара
    «назва + компанія» (властивість `key`) унікальна, тому конвеєр не
    знайде жодного дубліката, а всі поля проходять перевірки
    `RentalListing.__post_init__` — жодного відхиленого запису.
    """
    titles = _titles()
    cities = _plan_cities(count)
    items: list[dict[str, Any]] = []

    for index in range(count):
        title, level = titles[index % len(titles)]
        # Пар «назва + компанія» лише 30 × 12 = 360. Далі записи
        # розрізняє номер корпусу, тож набір будь-якого розміру
        # лишається без дублікатів, а перші 360 записів — незмінні.
        block = index // (len(titles) * len(COMPANIES))
        if block:
            title = f"{title}, корпус {block + 1}"
        company = COMPANIES[(index // len(titles)) % len(COMPANIES)]
        items.append(
            {
                "title": title,
                "company": company,
                "price": _price(index, level),
                "city": cities[index],
            }
        )

    _check_unique(items)
    return items


def _plan_cities(count: int) -> list[str]:
    """Розкладає міста за планом і перемішує їх без модуля random."""
    planned: list[str] = []
    for city, share in CITY_PLAN:
        planned.extend([city] * share)

    if count <= len(planned):
        planned = planned[:count]
    else:  # набір більший за план
        names = [city for city, _ in CITY_PLAN]
        while len(planned) < count:
            planned.append(names[len(planned) % len(names)])

    # Рівномірно розкладаємо міста по набору: інакше перша сторінка
    # складалася б з одного Дніпра, і посторінкове читання виглядало б
    # підозріло охайним.
    step = 7  # взаємно просте з довжиною
    spread: list[str] = [""] * len(planned)
    position = 0
    for city in planned:
        while spread[position]:
            position = (position + 1) % len(spread)
        spread[position] = city
        position = (position + step) % len(spread)
    return spread


def _check_unique(items: list[dict[str, Any]]) -> None:
    """Пара «назва + компанія» має бути унікальною.

    Інакше конвеєр порахує дублікати, і числа в методичці розійдуться.
    """
    keys = {(item["title"], item["company"]) for item in items}
    if len(keys) != len(items):
        raise RuntimeError(
            f"набір містить дублікати: {len(items)} записів, "
            f"{len(keys)} унікальних пар «назва + компанія»"
        )


# ─────────────────────────────────────────────────────── лічильники


class Counters:
    """Лічильники запитів і зʼєднань. Один екземпляр на сервер."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.requests = 0
        self.connections = 0
        self.routes: dict[str, int] = {}

    def count_connection(self) -> None:
        with self._lock:
            self.connections += 1

    def count_request(self, path: str) -> int:
        """Рахує звернення й повертає його порядковий номер для цього шляху.

        Номер потрібен маршрутам, поведінка яких залежить від спроби:
        /flaky віддає 500 на першу й другу, /throttled — 429 на першу.
        """
        with self._lock:
            self.requests += 1
            number = self.routes.get(path, 0) + 1
            self.routes[path] = number
            return number

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "routes": dict(self.routes),
                "requests": self.requests,
                "connections": self.connections,
            }

    def reset(self) -> None:
        with self._lock:
            self.requests = 0
            self.connections = 0
            self.routes.clear()


# ─────────────────────────────────────────────────────── обробник


class FakeApiHandler(BaseHTTPRequestHandler):
    """Обробник запитів. Один екземпляр на зʼєднання, не на запит."""

    # HTTP/1.1 обовʼязковий: без нього кожен запит відкривав би нове
    # зʼєднання, і дослід «ціна клієнта» завжди показував би
    # connections == requests.
    protocol_version = "HTTP/1.1"
    server_version = "FakeRentalAPI/1.0"
    sys_version = ""

    # Без TCP_NODELAY алгоритм Нейгла притримує другий запис (тіло
    # відповіді) до підтвердження першого (заголовків). На триманому
    # зʼєднанні це дає затримку близько 40 мс на кожну відповідь — і
    # дослід «ціна клієнта» показав би, що тримати зʼєднання
    # невигідно, хоча насправді навпаки.
    disable_nagle_algorithm = True

    # Проставляються під час створення сервера.
    listings: ClassVar[list[dict[str, Any]]] = []
    counters: ClassVar[Counters] = Counters()
    slow_seconds: ClassVar[float] = DEFAULT_SLOW
    latency: ClassVar[float] = DEFAULT_LATENCY
    quiet: ClassVar[bool] = False

    #: чи зараховано це зʼєднання до лічильника
    counted: bool = False

    # ------------------------------------------------------ службове

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        """Один рядок на запит: час, код відповіді, маршрут."""
        if self.quiet:
            return
        sys.stderr.write(f"{time.strftime('%H:%M:%S')}  {code}  {self.requestline}\n")
        sys.stderr.flush()

    def log_error(self, format: str, *args: Any) -> None:
        """Помилки розбору запиту виводяться тим самим рядком."""
        if not self.quiet:
            sys.stderr.write(f"{time.strftime('%H:%M:%S')}  " f"{format % args}\n")
            sys.stderr.flush()

    def setup(self) -> None:
        super().setup()
        # Зʼєднання зараховують під час першого запиту до справжнього
        # маршруту, а не тут: інакше /stats зіпсував би показник.
        self.counted = False

    def handle_one_request(self) -> None:
        """Обгортка, яка не дає обриву клієнта засипати екран трасуванням."""
        try:
            super().handle_one_request()
        except (ConnectionResetError, BrokenPipeError, TimeoutError):
            self.close_connection = True

    # ------------------------------------------------------ маршрути

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        if path in SERVICE_PATHS:
            self._service(path)
            return

        # Імітація мережі й повільного сервісу. Сервер багатопотоковий,
        # тож пауза одного запиту не затримує інші.
        if self.latency:
            time.sleep(self.latency)

        if not self.counted:
            self.counted = True
            self.counters.count_connection()
        number = self.counters.count_request(path)
        query = parse_qs(parsed.query)

        if path == "/listings":
            self._listings(query)
        elif path == "/flaky":
            self._flaky(number)
        elif path == "/throttled":
            self._throttled(number)
        elif path == "/missing":
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
        elif path == "/slow":
            self._slow()
        elif path == "/broken":
            self._broken()
        elif path == "/":
            self._json(HTTPStatus.OK, {"routes": sorted(self._known())})
        else:
            self._json(HTTPStatus.NOT_FOUND, {"error": f"unknown route: {path}"})

    def _known(self) -> list[str]:
        return [
            "/listings",
            "/flaky",
            "/throttled",
            "/missing",
            "/slow",
            "/broken",
            "/stats",
            "/reset",
        ]

    def _service(self, path: str) -> None:
        if path == "/stats":
            self._json(HTTPStatus.OK, self.counters.snapshot())
        else:
            self.counters.reset()
            self._json(HTTPStatus.OK, {"reset": True})

    # --------------------------------------------- нормальна видача

    def _listings(self, query: dict[str, list[str]]) -> None:
        page = _positive(query, "page", default=1)
        per_page = _positive(query, "per_page", default=DEFAULT_PER_PAGE)
        if page is None or per_page is None:
            self._json(HTTPStatus.BAD_REQUEST, {"error": "page і per_page мають бути цілими > 0"})
            return
        per_page = min(per_page, MAX_PER_PAGE)

        start = (page - 1) * per_page
        items = self.listings[start : start + per_page]
        self._json(
            HTTPStatus.OK,
            {
                "items": items,
                "page": page,
                "per_page": per_page,
                "total": len(self.listings),
            },
        )

    # ------------------------------------------------- імітація збоїв

    def _flaky(self, number: int) -> None:
        """500, 500, далі 200 — і так по колу, щоб дослід можна було повторити."""
        if number % 3 in (1, 2):
            self._json(
                HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "тимчасовий збій", "attempt": number}
            )
        else:
            self._json(HTTPStatus.OK, {"items": self.listings[:3], "attempt": number})

    def _throttled(self, number: int) -> None:
        """429 з Retry-After: 1, далі 200 — теж по колу."""
        if number % 2 == 1:
            self._json(
                HTTPStatus.TOO_MANY_REQUESTS,
                {"error": "забагато запитів", "attempt": number},
                extra={"Retry-After": "1"},
            )
        else:
            self._json(HTTPStatus.OK, {"items": self.listings[:3], "attempt": number})

    def _slow(self) -> None:
        """Відповідає із затримкою — щоб спрацював таймаут клієнта."""
        time.sleep(self.slow_seconds)
        self._json(HTTPStatus.OK, {"items": [], "slept": self.slow_seconds})

    def _broken(self) -> None:
        """200, але тіло не є JSON: клієнт має впасти на розборі, а не на коді."""
        body = b"{'items': [ this is not JSON at all "
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ---------------------------------------------------- надсилання

    def _json(
        self, status: HTTPStatus, payload: dict[str, Any], extra: dict[str, str] | None = None
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        # Content-Length обовʼязковий: без нього HTTP/1.1 не зможе
        # лишити зʼєднання відкритим, і лічильник зʼєднань зросте.
        self.send_header("Content-Length", str(len(body)))
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)


def _positive(query: dict[str, list[str]], name: str, default: int) -> int | None:
    """Ціле число з рядка запиту; None означає некоректне значення."""
    values = query.get(name)
    if not values:
        return default
    try:
        number = int(values[0])
    except ValueError:
        return None
    return number if number > 0 else None


# ───────────────────────────────────────────────────────── запуск


class FakeServer(ThreadingHTTPServer):
    """Багатопотоковий сервер із довшою чергою очікування зʼєднань."""

    request_queue_size = REQUEST_QUEUE_SIZE
    daemon_threads = True


def make_server(
    host: str, port: int, count: int, slow: float, quiet: bool, latency: float = DEFAULT_LATENCY
) -> FakeServer:
    """Збирає сервер. Винесено окремо, щоб його можна було запустити з тесту."""
    listings = build_listings(count)
    counters = Counters()

    class Handler(FakeApiHandler):
        pass

    Handler.listings = listings
    Handler.counters = counters
    Handler.slow_seconds = slow
    Handler.quiet = quiet
    Handler.latency = latency

    return FakeServer((host, port), Handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Підставний API оголошень про оренду для заняття № 10"
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"адреса (усталено {DEFAULT_HOST})")
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"порт (усталено {DEFAULT_PORT}); " f"0 — обере система",
    )
    parser.add_argument(
        "--total",
        "--count",
        dest="total",
        type=int,
        default=DEFAULT_COUNT,
        help=f"скільки оголошень у наборі " f"(усталено {DEFAULT_COUNT})",
    )
    parser.add_argument(
        "--latency",
        type=float,
        default=DEFAULT_LATENCY,
        help="затримка кожної відповіді в секундах " "(усталено 0)",
    )
    parser.add_argument(
        "--slow",
        type=float,
        default=DEFAULT_SLOW,
        help=f"затримка маршруту /slow у секундах " f"(усталено {DEFAULT_SLOW:g})",
    )
    parser.add_argument("--quiet", action="store_true", help="не друкувати кожен запит")
    args = parser.parse_args(argv)

    if args.total < 1:
        parser.error("--total має бути додатним")
    if args.latency < 0:
        parser.error("--latency не може бути відʼємною")

    try:
        server = make_server(args.host, args.port, args.total, args.slow, args.quiet, args.latency)
    except OSError as exc:
        print(f"не вдалося зайняти {args.host}:{args.port} — {exc}", file=sys.stderr)
        print(
            "порт уже зайнятий попереднім запуском; зупиніть його "
            "або візьміть інший номер ключем --port",
            file=sys.stderr,
        )
        return 1

    bound = server.socket.getsockname()
    host, port = str(bound[0]), int(bound[1])
    print(f"Підставний API слухає http://{host}:{port}")
    print(f"Оголошень у наборі: {args.total}")
    print(f"Затримка відповіді: {args.latency * 1000:g} мс")
    sys.stdout.flush()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nсервер зупинено")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
