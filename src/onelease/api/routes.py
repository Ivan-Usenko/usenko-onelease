"""Маршрути API: п'ять операцій над оголошеннями.

Адреса каже «що», метод HTTP — «що з ним зробити». Фільтри й
посторінковість — не нові ресурси, а параметри запиту.
"""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import ValidationError

from onelease.api.deps import Repo
from onelease.api.schemas import (
    CityCount,
    Health,
    Page,
    RentalListingCreate,
    RentalListingOut,
)
from onelease.errors import DuplicateError
from onelease.services.schemas import RentalListingIn

router = APIRouter()

MAX_LIMIT = 100
MAX_CITIES = 50


@router.get("/health", response_model=Health, tags=["service"])
def health(repo: Repo) -> Health:
    """Стан сервісу й кількість оголошень у сховищі."""
    return Health(status="ok", listings=repo.count())


@router.get("/listings", response_model=Page, tags=["listings"])
def list_listings(
    repo: Repo,
    city: Annotated[str | None, Query(description="точна назва міста")] = None,
    min_price: Annotated[int | None, Query(ge=0, description="мінімальна ціна, грн")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT, description="розмір сторінки")] = 20,
    offset: Annotated[int, Query(ge=0, description="скільки пропустити")] = 0,
) -> Page:
    """Сторінка оголошень із фільтрами.

    `total` рахується за тими самими фільтрами, що й вибірка, тож клієнт
    може намалювати нумерацію сторінок.
    """
    records = repo.search(city=city, min_price=min_price, limit=limit, offset=offset)
    return Page(
        items=[RentalListingOut.of(r) for r in records],
        total=repo.count_matching(city=city, min_price=min_price),
        limit=limit,
        offset=offset,
    )


@router.get(
    "/listings/{listing_id}",
    response_model=RentalListingOut,
    tags=["listings"],
    responses={404: {"description": "оголошення не існує"}},
)
def get_listing(listing_id: int, repo: Repo) -> RentalListingOut:
    """Одне оголошення за ідентифікатором."""
    record = repo.get(listing_id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"оголошення {listing_id} не існує",
        )
    return RentalListingOut.of(record)


@router.post(
    "/listings",
    response_model=RentalListingOut,
    status_code=status.HTTP_201_CREATED,
    tags=["listings"],
    responses={409: {"description": "така пара «назва + компанія» вже є"}},
)
def create_listing(payload: RentalListingCreate, repo: Repo) -> RentalListingOut:
    """Створює оголошення.

    Дані проходять ту саму модель межі й доменні правила, що й записи
    конвеєра: API не вводить власних правил нормалізації.
    """
    try:
        listing = RentalListingIn.model_validate(payload.model_dump()).to_domain()
    except (ValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"оголошення не пройшло перевірку: {exc}",
        ) from exc

    try:
        record = repo.add_one(listing)
    except DuplicateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return RentalListingOut.of(record)


@router.get("/stats/cities", response_model=list[CityCount], tags=["stats"])
def top_cities(
    repo: Repo,
    limit: Annotated[int, Query(ge=1, le=MAX_CITIES)] = 5,
) -> list[CityCount]:
    """Міста з найбільшою кількістю оголошень."""
    return [CityCount(city=c, count=n) for c, n in repo.top_cities(limit=limit)]
