"""Моделі читання: те, що сервіси віддають назовні разом з ідентифікатором."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RentalListingRecord:
    """Оголошення разом з його ідентифікатором у сховищі.

    Доменна RentalListing ідентифікатора не має: id — це властивість рядка
    в таблиці, а не оголошення як поняття. Але API мусить посилатися на
    конкретний запис, тому між доменом і HTTP-рівнем стоїть ця модель.
    """

    id: int
    title: str
    company: str
    price: int | None
    city: str
