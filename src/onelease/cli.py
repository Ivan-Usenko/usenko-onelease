import argparse
import logging
from collections.abc import Callable
from pathlib import Path

from .config import Settings
from .errors import OneleaseError, SourceError
from .logging_setup import setup
from .services.pipeline import Pipeline, PipelineStats
from .services.ports import Source
from .sources.csv_file import CsvSource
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


def run_with_storage(sources: list[Source], db_path: Path) -> PipelineStats:
    """Створює схему, якщо її немає, і пише потік оголошень у базу."""
    engine = make_engine(db_path)
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    with session_scope(factory) as session:
        return Pipeline(sources).run_into(SqlRentalListingRepository(session))


def main() -> None:
    parser = argparse.ArgumentParser(prog="onelease")
    parser.add_argument("paths", nargs="+", type=Path, help="файл із даними")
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
        sources = [build_source(p) for p in args.paths]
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
        print(f"Записанов базі:    {stats.stored}")


if __name__ == "__main__":
    main()
