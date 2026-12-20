from collections.abc import Iterable, Iterator
from typing import Any, Protocol

from onelease.domain.models import RentalListing
from onelease.services.read_models import RentalListingRecord


class Source(Protocol):
    """Будь-що, що віддає сирі записи для конвеєра."""

    name: str

    def read(self) -> Iterator[dict[str, Any]]: ...


class RentalListingSink(Protocol):
    """Будь-що, куди можна скласти оголошення. Більшого конвеєру не треба."""

    def add_many(self, listings: Iterable[RentalListing]) -> int:
        """Записує пачками; повторний запуск не створює дублікатів."""
        ...


class RentalListingRepository(RentalListingSink, Protocol):
    """Повне сховище: запис плюс усі запити, потрібні API і звітам."""

    def add_one(self, listing: RentalListing) -> RentalListingRecord:
        """Записує одне оголошення; на дублікат кидає DuplicateError."""
        ...

    def count(self) -> int: ...

    def get(self, listing_id: int) -> RentalListingRecord | None: ...

    def search(
        self,
        city: str | None = None,
        min_price: int | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[RentalListingRecord]: ...

    def count_matching(
        self,
        city: str | None = None,
        min_price: int | None = None,
    ) -> int: ...

    def by_city(self, city: str) -> list[RentalListing]: ...

    def top_cities(self, limit: int = 5) -> list[tuple[str, int]]: ...

    def average_price(self) -> float | None: ...
