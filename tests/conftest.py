import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session

from onelease.domain.models import RentalListing
from onelease.errors import StorageError
from onelease.storage.db import make_engine, make_session_factory, session_scope
from onelease.storage.models import Base
from onelease.storage.repository import SqlRentalListingRepository


class FakeSource:
    def __init__(self, rows: list[dict[str, Any]], name: str = "fake") -> None:
        self.name = name
        self._rows = rows

    def read(self) -> Iterator[dict[str, Any]]:
        yield from self._rows


@pytest.fixture
def source() -> dict[str, Any]:
    """Один коректний сирий запис."""
    return {"title": "Title 1", "company": "C1", "price": "1500", "city": "Київ"}


@pytest.fixture
def rows(source: dict[str, Any]) -> list[dict[str, Any]]:
    """1 валідний, 1 дублікат, 1 битий, 1 без ціни."""
    return [
        source,
        {"title": "T1", "company": "C1", "price": "1500", "city": "Київ"},
        {"title": "", "company": "C2", "price": "900", "city": "Львів"},
        {"title": "T2", "company": "C2", "price": "за домовленістю", "city": "Львів"},
    ]


@pytest.fixture
def jsonl_file(tmp_path: Path, rows: list[dict[str, Any]]) -> Path:
    """Тимчасовий .jsonl – зникає разом із tmp_path."""
    path = tmp_path / "lease.jsonl"
    body = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows)
    path.write_text(body + "\n", encoding="utf-8")
    return path


@pytest.fixture
def session(tmp_path: Path) -> Iterator[Session]:
    """Порожня база на один тест – у тимчасовому каталозі, не в проєкті."""
    engine = make_engine(tmp_path / "test.db")
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    db = factory()
    yield db
    db.close()
    engine.dispose()


def _item(
    title: str = "Flat", company: str = "Acme", price: int | None = 100, city: str = "Kyiv"
) -> RentalListing:
    return RentalListing(title=title, company=company, price=price, city=city)


@pytest.fixture
def repo(session: Session) -> SqlRentalListingRepository:
    return SqlRentalListingRepository(session, batch_size=2)


def test_empty_storage(repo: SqlRentalListingRepository) -> None:
    assert repo.count() == 0
    assert repo.by_city("Kyiv") == []
    assert repo.top_cities() == []
    assert repo.average_price() is None


def test_add_many_writes_rows(repo: SqlRentalListingRepository) -> None:
    items = [_item("A"), _item("B"), _item("C")]
    assert repo.add_many(items) == 3
    assert repo.count() == 3


def test_second_write_adds_nothing(repo: SqlRentalListingRepository) -> None:
    items = [_item("A"), _item("B")]
    repo.add_many(items)
    assert repo.add_many(items) == 0
    assert repo.count() == 2


def test_duplicate_inside_one_batch(repo: SqlRentalListingRepository) -> None:
    assert repo.add_many([_item("A"), _item("A")]) == 1
    assert repo.count() == 1


def test_same_title_other_company_is_new_row(repo: SqlRentalListingRepository) -> None:
    assert repo.add_many([_item("A", "Acme"), _item("A", "Beta")]) == 2
    assert repo.count() == 2


def test_by_city_filters_and_keeps_insert_order(repo: SqlRentalListingRepository) -> None:
    repo.add_many([_item("B", city="Kyiv"), _item("A", city="Lviv"), _item("C", city="Kyiv")])
    assert [x.title for x in repo.by_city("Kyiv")] == ["B", "C"]


def test_top_cities_sorted_by_count(repo: SqlRentalListingRepository) -> None:
    repo.add_many([_item("1", city="Kyiv"), _item("2", city="Lviv"), _item("3", city="Lviv")])
    assert repo.top_cities(limit=1) == [("Lviv", 2)]


def test_average_price_ignores_null(repo: SqlRentalListingRepository) -> None:
    repo.add_many([_item("A", price=100), _item("B", price=300), _item("C", price=None)])
    assert repo.average_price() == 200.0


def test_failed_transaction_rolls_everything_back(tmp_path: Path) -> None:
    """Помилка в середині транзакції не має лишити половину записів."""
    engine = make_engine(tmp_path / "rollback.db")
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)

    with (
        pytest.raises(StorageError, match="transaction failed"),
        session_scope(factory) as session,
    ):
        SqlRentalListingRepository(session).add_many([_item("A"), _item("B")])
        raise RuntimeError("щось пішло не так уже після запису")

    with session_scope(factory) as session:
        assert SqlRentalListingRepository(session).count() == 0
    engine.dispose()
