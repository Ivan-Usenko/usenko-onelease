"""Залежності веб-частини — композиційний корінь API, як cli.py для консолі.

Час життя обʼєктів різний, і плутати його не можна:
    налаштування  — весь процес (читаються з середовища один раз);
    двигун бази   — весь процес (тримає пул зʼєднань);
    сесія         — один запит (транзакція не перетинає межі запиту);
    репозиторій   — один запит (обгортка навколо сесії).
"""

from collections.abc import Iterator
from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from onelease.config import Settings
from onelease.errors import StorageError
from onelease.services.ports import RentalListingRepository
from onelease.storage.db import make_engine, make_session_factory
from onelease.storage.models import Base
from onelease.storage.repository import SqlRentalListingRepository


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Налаштування — одні на процес."""
    return Settings()


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """Двигун бази — один на процес: він тримає пул зʼєднань."""
    path = get_settings().db_path
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = make_engine(path)
    Base.metadata.create_all(engine)
    return engine


def get_session() -> Iterator[Session]:
    """Сесія живе рівно один запит і закривається після відповіді.

    Усе до yield виконується перед обробником, усе після — після нього,
    навіть якщо обробник кинув виняток. Успішний запит фіксує транзакцію,
    невдалий — відкочує, тож половини змін у базі не лишається.
    """
    session = make_session_factory(get_engine())()
    try:
        yield session
        session.commit()
    except SQLAlchemyError as exc:
        session.rollback()
        raise StorageError(f"помилка сховища: {exc}") from exc
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_repository(
    session: Annotated[Session, Depends(get_session)],
) -> RentalListingRepository:
    """Репозиторій — обгортка навколо сесії запиту."""
    return SqlRentalListingRepository(session)


# Залежність описується один раз і далі використовується як тип.
Repo = Annotated[RentalListingRepository, Depends(get_repository)]
