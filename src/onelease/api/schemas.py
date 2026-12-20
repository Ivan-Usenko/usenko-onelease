"""Схеми HTTP-рівня: що API приймає й що повертає.

Це третій опис оголошення поряд із доменною RentalListing (правила
коректності) і RentalListingRow (як лежить у таблиці). Схема відповіді
визначає, що бачить клієнт; схема запиту — що він має право надіслати.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from onelease.services.read_models import RentalListingRecord


class RentalListingOut(BaseModel):
    """Оголошення у відповіді API."""

    # from_attributes дозволяє будувати схему з обʼєкта, а не лише зі словника.
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    company: str
    price: int | None = None
    city: str

    @classmethod
    def of(cls, record: RentalListingRecord) -> RentalListingOut:
        return cls.model_validate(record)


class RentalListingCreate(BaseModel):
    """Тіло запиту POST /listings: те, що клієнт має право надіслати.

    Поля id тут немає: ідентифікатор призначає сховище, а не клієнт.
    Зайві поля відхиляються, щоб помилка в назві поля не губилася мовчки.
    """

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    company: str = Field(min_length=1, max_length=200)
    price: int | None = Field(default=None, gt=0)
    city: str = Field(default="", max_length=100)


class Page(BaseModel):
    """Сторінка результатів разом із загальною кількістю."""

    items: list[RentalListingOut]
    total: int
    limit: int
    offset: int


class CityCount(BaseModel):
    """Один рядок статистики: місто й кількість оголошень у ньому."""

    city: str
    count: int


class Health(BaseModel):
    """Відповідь GET /health: сервіс живий і бачить сховище."""

    status: str
    listings: int
