from collections.abc import Iterator
from typing import Any, Protocol
from collections.abc import Iterable

from onelease.domain.models import RentalListing


class Source(Protocol):
    """Будь-що, що віддає сирі записи для конвеєра."""

    name: str

    def read(self) -> Iterator[dict[str, Any]]: ...


class RentalListingRepository(Protocol):
    def add_many(self, listings: Iterable[RentalListing]) -> int:
        """Записує пачками; повторний запуск не створює дублікатів."""
        ...

    def count(self) -> int: ...

    def by_city(self, city: str) -> list[RentalListing]: ...

    def top_cities(self, limit: int = 5) -> list[tuple[str, int]]: ...

    def average_price(self) -> float | None: ...
