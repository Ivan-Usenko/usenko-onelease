from sqlalchemy import UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class RentalListingRow(Base):
    __tablename__ = "rental_listings"
    __table_args__ = (UniqueConstraint("title", "company", name="uq_listing_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str]
    company: Mapped[str]
    price: Mapped[int | None]
    city: Mapped[str] = mapped_column(index=True)
