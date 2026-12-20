"""Фікстури для тестів API.

Тести не запускають uvicorn і не ходять у мережу: TestClient звертається
до застосунку напряму. Справжню сесію підмінено тестовою через
dependency_overrides — для цього залежності й винесено в окремі функції.
Фікстура `session` (порожня база в tmp_path) — із tests/conftest.py.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from onelease.api.app import create_app
from onelease.api.deps import get_engine, get_session, get_settings
from onelease.domain.models import RentalListing
from onelease.storage.repository import SqlRentalListingRepository

# Шість оголошень: три міста, різні ціни, одне без ціни.
LISTINGS = [
    RentalListing(title="flat a", company="Alpha", price=10000, city="Київ"),
    RentalListing(title="flat b", company="Alpha", price=20000, city="Київ"),
    RentalListing(title="flat c", company="Beta", price=None, city="Київ"),
    RentalListing(title="flat d", company="Beta", price=35000, city="Львів"),
    RentalListing(title="flat e", company="Gamma", price=5000, city="Львів"),
    RentalListing(title="flat f", company="Gamma", price=50000, city="Одеса"),
]


@pytest.fixture
def app(session: Session) -> Iterator[FastAPI]:
    """Застосунок, у якому справжню сесію підмінено тестовою."""
    application = create_app()
    application.dependency_overrides[get_session] = lambda: session
    yield application
    application.dependency_overrides.clear()


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    """Клієнт до порожньої бази."""
    return TestClient(app)


@pytest.fixture
def filled(app: FastAPI, session: Session) -> TestClient:
    """Клієнт до бази з шістьма оголошеннями (LISTINGS)."""
    SqlRentalListingRepository(session).add_many(LISTINGS)
    session.commit()
    return TestClient(app)


@pytest.fixture
def real_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Застосунок без жодних підмін: справжні налаштування, двигун і сесії.

    База лежить у тимчасовому каталозі. Кеші налаштувань і двигуна
    скидаються до й після тесту, інакше тест узяв би чужу базу.
    """
    monkeypatch.setenv("DB_PATH", str(tmp_path / "real.db"))
    get_settings.cache_clear()
    get_engine.cache_clear()
    with TestClient(create_app()) as test_client:
        yield test_client
    get_engine().dispose()
    get_settings.cache_clear()
    get_engine.cache_clear()
