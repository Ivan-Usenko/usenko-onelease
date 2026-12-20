"""Фабрика застосунку FastAPI й обробники винятків рівня застосунку.

Запуск:
    uvicorn onelease.api.app:app --reload
"""

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from onelease.api.routes import router
from onelease.errors import StorageError

logger = logging.getLogger(__name__)

DESCRIPTION = """
API оголошень про оренду нерухомості.

Дані збирає конвеєр onelease з файлів і зовнішнього API; цей сервіс
віддає їх будь-якому клієнту: браузеру, застосунку, сусідньому сервісу.
"""


def storage_is_unavailable(request: Request, exc: Exception) -> JSONResponse:
    """Збій сховища — це 503, а не 500: клієнту варто спробувати пізніше.

    Подробиці лишаються в журналі; клієнт не бачить ані трасування,
    ані назв внутрішніх класів.
    """
    logger.error("сховище недоступне: %s", exc)
    return JSONResponse(
        status_code=503,
        content={"detail": "сховище тимчасово недоступне"},
    )


def create_app() -> FastAPI:
    """Фабрика застосунку: тест може зібрати власний із власними залежностями."""
    app = FastAPI(title="Onelease API", version="0.1.0", description=DESCRIPTION)
    app.include_router(router)
    app.add_exception_handler(StorageError, storage_is_unavailable)
    # Збій драйвера бази, що вилетів просто з обробника, — теж 503.
    app.add_exception_handler(SQLAlchemyError, storage_is_unavailable)
    return app


app = create_app()
