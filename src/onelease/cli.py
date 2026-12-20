import argparse
import logging
from collections.abc import Callable
from pathlib import Path

from .config import Settings
from .errors import OneleaseError, SourceError
from .logging_setup import setup
from .services.pipeline import Pipeline, PipelineStats
from .services.ports import Source
from .sources.api import ApiSource
from .sources.async_api import AsyncApiSource
from .sources.async_client import DEFAULT_CONCURRENCY, make_async_client
from .sources.csv_file import CsvSource
from .sources.http_client import make_client, mask
from .sources.jsonl import JsonlSource
from .storage.db import make_engine, make_session_factory, session_scope
from .storage.models import Base
from .storage.repository import SqlRentalListingRepository

logger = logging.getLogger(__name__)

FACTORIES: dict[str, Callable[[Path], Source]] = {
    ".jsonl": JsonlSource,
    ".csv": CsvSource,
}


def build_source(path: Path) -> Source:
    try:
        factory = FACTORIES[path.suffix]
    except KeyError:
        raise SourceError(f"unsupported file type: {path.suffix}") from None

    return factory(path)


def _build_api_source(args: argparse.Namespace, base_url: str, token: str) -> Source:
    """Один ключ --async-api вирішує, яке джерело збере композиційний корінь.

    Більше ніде в коді про вибір між синхронним і асинхронним джерелом
    знати не треба: обидва реалізують той самий протокол Source.
    """
    if args.async_api:
        client = make_async_client(base_url, token, concurrency=args.concurrency)
        return AsyncApiSource(client, concurrency=args.concurrency)
    return ApiSource(make_client(base_url, token))


def build_sources(args: argparse.Namespace, settings: Settings) -> list[Source]:
    """Збирає джерела з файлів і, якщо задано адресу, з API.

    Ключ --api-url перекриває адресу з .env і змінних середовища.
    """
    sources: list[Source] = [build_source(path) for path in args.paths]
    base_url = args.api_url or settings.api_base_url
    if base_url:
        logger.info("джерело API: %s (токен %s)", base_url, mask(settings.api_token))
        sources.append(_build_api_source(args, base_url, settings.api_token))
    if not sources:
        raise SourceError("не вказано жодного джерела: файл або --api-url")
    return sources


def run_with_storage(sources: list[Source], db_path: Path) -> PipelineStats:
    """Створює схему, якщо її немає, і пише потік оголошень у базу."""
    engine = make_engine(db_path)
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    with session_scope(factory) as session:
        return Pipeline(sources).run_into(SqlRentalListingRepository(session))


def _positive_int(value: str) -> int:
    """Тип для argparse: ціле число, більше за нуль."""
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("має бути цілим числом, більшим за 0")
    return number


def main() -> None:
    parser = argparse.ArgumentParser(prog="onelease")
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        help="файли з даними (необовʼязкові, якщо задано API)",
    )
    parser.add_argument(
        "--api-url",
        metavar="URL",
        help="базова адреса API; перекриває значення з .env",
    )
    parser.add_argument(
        "--async-api",
        action="store_true",
        help="читати сторінки API паралельно (асинхронне джерело)",
    )
    parser.add_argument(
        "--concurrency",
        type=_positive_int,
        default=DEFAULT_CONCURRENCY,
        metavar="N",
        help=f"скільки запитів одночасно з --async-api "
        f"(за замовчуванням {DEFAULT_CONCURRENCY})",
    )
    parser.add_argument(
        "--db",
        type=Path,
        metavar="PATH",
        help="записувати результат у базу SQLite за цим шляхом",
    )
    parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="перекриває значення з .env і змінних середовища",
    )
    args = parser.parse_args()

    settings = Settings()
    setup(args.log_level or settings.log_level)

    try:
        sources = build_sources(args, settings)
        if args.db is None:
            stats = Pipeline(sources).run()
        else:
            stats = run_with_storage(sources, args.db)
    except OneleaseError as exc:
        logger.error("%s", exc)
        raise SystemExit(1) from exc

    print(f"Прочитано записів:  {stats.read}")
    print(f"Відхилено:          {stats.invalid}")
    print(f"Дублікатів:         {stats.duplicates}")
    print(f"Залишилось:         {stats.kept}")
    for name, count in stats.by_source.items():
        print(f"   з {name}: {count}")

    if args.db is not None:
        print(f"Записано в базі:    {stats.stored}")


if __name__ == "__main__":
    main()
