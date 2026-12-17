import logging
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from itertools import islice

from pydantic import ValidationError

from ..domain.models import RentalListing
from ..domain.parse import to_rental_listing
from .ports import RentalListingRepository, Source
from .schemas import RentalListingIn

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class PipelineStats:
    read: int = 0
    invalid: int = 0
    duplicates: int = 0
    kept: int = 0
    stored: int = 0
    by_source: Counter[str] = field(default_factory=Counter)
    by_city: Counter[str] = field(default_factory=Counter)


class Pipeline:
    def __init__(self, sources: list[Source]) -> None:
        self._sources = sources

    def _stream(self, stats: PipelineStats) -> Iterator[RentalListing]:
        """Ліниво віддає унікальні валідні оголошення й оновлює статистику."""
        seen: set[tuple[str, str]] = set()
        for source in self._sources:
            for listing in self._parse(source, stats):
                if listing.key in seen:
                    stats.duplicates += 1
                    continue
                seen.add(listing.key)
                stats.kept += 1
                stats.by_source[source.name] += 1
                stats.by_city[listing.city] += 1
                yield listing

    def run(self) -> PipelineStats:
        stats = PipelineStats()
        logger.info("start processing %d source(s)", len(self._sources))
        for _ in self._stream(stats):
            pass
        self._log_summary(stats)
        return stats

    def run_into(self, repository: RentalListingRepository) -> PipelineStats:
        """Веде потік оголошень одразу у сховище, не збираючи їх у список."""
        stats = PipelineStats()
        logger.info("start processing %d source(s) into storage", len(self._sources))
        stats.stored = repository.add_many(self._stream(stats))
        self._log_summary(stats)
        return stats

    @staticmethod
    def _log_summary(stats: PipelineStats) -> None:
        logger.info(
            "done: kept %d, invalid %d, duplicates %d",
            stats.kept,
            stats.invalid,
            stats.duplicates,
        )
        if stats.invalid:
            logger.warning("skipped %d invalid rows", stats.invalid)

    @staticmethod
    def _parse(source: Source, stats: PipelineStats) -> Iterator[RentalListing]:
        for row in source.read():
            stats.read += 1
            try:
                yield RentalListingIn.model_validate(row).to_domain()
            except ValidationError as exc:
                stats.invalid += 1
                logger.debug("skip row: %d validation errors", exc.error_count())
                continue


def parse_all(rows: Iterable[dict[str, str]], stats: PipelineStats) -> Iterator[RentalListing]:
    for row in rows:
        stats.read += 1
        listing = to_rental_listing(row)
        if listing is None:
            stats.invalid += 1
            continue
        yield listing


def deduplicate(items: Iterable[RentalListing], stats: PipelineStats) -> Iterator[RentalListing]:
    seen: set[tuple[str, str]] = set()
    for listing in items:
        if listing.key in seen:
            stats.duplicates += 1
            continue
        seen.add(listing.key)
        yield listing


def count_by_city(items: Iterable[RentalListing]) -> Counter[str]:
    return Counter(vacancy.city for vacancy in items)


def collect(items: Iterable[RentalListing], stats: PipelineStats) -> None:
    for listing in items:
        stats.kept += 1
        stats.by_city[listing.city] += 1
        price = listing.price
        if price is None:
            continue


def batched(items: Iterable[RentalListing], size: int) -> Iterator[tuple[RentalListing, ...]]:
    iterator = iter(items)
    while batch := tuple(islice(iterator, size)):
        yield batch
