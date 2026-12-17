from collections.abc import Iterable
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from onelease.domain.models import RentalListing
from onelease.storage.models import RentalListingRow


def _to_row(item: RentalListing) -> dict[str, object]:
    return {
        "title": item.title,
        "company": item.company,
        "price": item.price,
        "city": item.city,
    }


def _from_row(r: RentalListingRow) -> RentalListing:
    return RentalListing(title=r.title, company=r.company, price=r.price, city=r.city)


class SqlRentalListingRepository:
    def __init__(self, session: Session, batch_size: int = 1000) -> None:
        self._session = session
        self._batch_size = batch_size

    def add_many(self, listings: Iterable[RentalListing]) -> int:
        """Записує пачками; повторний запуск не створює дублікатів."""
        written = 0
        batch: list[dict[str, object]] = []
        for item in listings:
            batch.append(_to_row(item))
            if len(batch) >= self._batch_size:
                written += self._flush(batch)
                batch = []
        if batch:
            written += self._flush(batch)
        return written

    def _flush(self, batch: list[dict[str, object]]) -> int:
        stmt = (
            insert(RentalListingRow)
            .on_conflict_do_nothing(index_elements=["title", "company"])
            .returning(RentalListingRow.id)
        )
        result = self._session.execute(stmt, batch)
        written = len(result.all())
        self._session.flush()
        return written

    def count(self) -> int:
        stmt = select(func.count()).select_from(RentalListingRow)
        return int(self._session.execute(stmt).scalar_one())

    def by_city(self, city: str) -> list[RentalListing]:
        rows = self._session.scalars(
            select(RentalListingRow)
            .where(RentalListingRow.city == city)
            .order_by(RentalListingRow.id)
        ).all()
        return [_from_row(r) for r in rows]

    def top_cities(self, limit: int = 5) -> list[tuple[str, int]]:
        rows = self._session.execute(
            select(RentalListingRow.city, func.count().label("n"))
            .group_by(RentalListingRow.city)
            .order_by(func.count().desc())
            .limit(limit)
        ).all()
        return [(city, int(n)) for city, n in rows]

    def average_price(self) -> float | None:
        value: Decimal | float | None = self._session.execute(
            select(func.avg(RentalListingRow.price))
        ).scalar_one()
        return None if value is None else float(value)
