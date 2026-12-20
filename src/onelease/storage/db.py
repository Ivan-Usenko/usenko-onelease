from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from onelease.errors import StorageError


def make_engine(path: Path, echo: bool = False) -> Engine:
    # Веб-сервер обробляє запити в різних потоках, а SQLite за замовчуванням
    # забороняє користуватися зʼєднанням не з того потоку, де його створено.
    # Безпеку забезпечує інше: кожен запит отримує власну сесію.
    engine = create_engine(
        f"sqlite:///{path}",
        echo=echo,
        future=True,
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _enable_foreign_keys(connection: Any, _record: Any) -> None:
        connection.execute("PRAGMA foreign_keys=ON")

    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Generator[Session]:
    session = factory()
    try:
        yield session
        session.commit()
    except Exception as exc:
        session.rollback()
        raise StorageError(f"transaction failed: {exc}") from exc
    finally:
        session.close()
