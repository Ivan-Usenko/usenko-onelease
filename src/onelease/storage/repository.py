from collections.abc import Iterable
from decimal import Decimal

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from onelease.domain.models import RentalListing
from onelease.errors import DuplicateError
from onelease.services.read_models import RentalListingRecord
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


def _to_record(r: RentalListingRow) -> RentalListingRecord:
    return RentalListingRecord(
        id=r.id, title=r.title, company=r.company, price=r.price, city=r.city
    )


def _filters(city: str | None, min_price: int | None) -> list[ColumnElement[bool]]:
    """Умови відбору, спільні для вибірки й підрахунку.

    Вибірка й підрахунок мусять фільтрувати однаково, інакше total
    у відповіді API не збігатиметься з кількістю знайденого.
    """
    conditions: list[ColumnElement[bool]] = []
    if city is not None:
        conditions.append(RentalListingRow.city == city)
    if min_price is not None:
        conditions.append(RentalListingRow.price >= min_price)
    return conditions


class SqlRentalListingRepository:
    def __init__(self, session: Session, batch_size: int = 1000) -> None:
        self._session = session
        self._batch_size = batch_size

    # ------------------------------------------------------------ запис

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

    def add_one(self, listing: RentalListing) -> RentalListingRecord:
        """Записує одне оголошення й повертає його разом з ідентифікатором.

        На відміну від add_many, дублікат тут не мовчазний пропуск, а
        помилка: клієнт API просив створити саме цей запис.
        """
        stmt = (
            insert(RentalListingRow)
            .values(**_to_row(listing))
            .on_conflict_do_nothing(index_elements=["title", "company"])
            .returning(RentalListingRow.id)
        )
        new_id = self._session.execute(stmt).scalar_one_or_none()
        if new_id is None:
            raise DuplicateError(f"оголошення «{listing.title}» від «{listing.company}» вже існує")
        self._session.flush()
        return RentalListingRecord(
            id=new_id,
            title=listing.title,
            company=listing.company,
            price=listing.price,
            city=listing.city,
        )

    # ----------------------------------------------------------- читання

    def count(self) -> int:
        stmt = select(func.count()).select_from(RentalListingRow)
        return int(self._session.execute(stmt).scalar_one())

    def get(self, listing_id: int) -> RentalListingRecord | None:
        row = self._session.get(RentalListingRow, listing_id)
        return None if row is None else _to_record(row)

    def search(
        self,
        city: str | None = None,
        min_price: int | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[RentalListingRecord]:
        statement = select(RentalListingRow)
        for condition in _filters(city, min_price):
            statement = statement.where(condition)
        # Сортування обовʼязкове: без нього сторінки можуть перетинатися.
        rows = self._session.scalars(
            statement.order_by(RentalListingRow.id).limit(limit).offset(offset)
        ).all()
        return [_to_record(row) for row in rows]

    def count_matching(
        self,
        city: str | None = None,
        min_price: int | None = None,
    ) -> int:
        statement = select(func.count()).select_from(RentalListingRow)
        for condition in _filters(city, min_price):
            statement = statement.where(condition)
        return int(self._session.execute(statement).scalar_one())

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
