import logging
from itertools import islice
from pathlib import Path
from typing import Any

import pytest

from onelease.cli import main
from onelease.domain.models import RentalListing
from onelease.services.pipeline import PipelineStats, parse_all
from onelease.services.schemas import RentalListingIn
from onelease.sources.jsonl import JsonlSource


@pytest.mark.parametrize(
    "title, company, price",
    [
        ("   ", "Company 1", 100),
        ("house", "", 100),
        ("house", "Company 1", -5),
        ("house", "Company 1", 0),
    ],
)
def test_invalid_rental_listing_rejected(title: str, company: str, price: int) -> None:
    with pytest.raises(ValueError):
        RentalListing(title, company, price, "Київ")


def test_frozen_model_is_hashable() -> None:
    a = RentalListing("house", "Company 1", 100, "Київ")
    b = RentalListing("house", "Company 1", 100, "Київ")
    assert len({a, b}) == 1


def make(**overrides: object) -> RentalListing:
    """Будує валідну вакансію, замінюючи лише потрібні поля."""
    data: dict[str, object] = {"title": "T1", "company": "Acme", "price": 1500, "city": "Київ"}
    data.update(overrides)
    return RentalListing(**data)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"title": ""}, "title must not be empty"),
        ({"title": " "}, "title must not be empty"),
        ({"company": ""}, "company must not be empty"),
        ({"price": 0}, "price must be positive"),
    ],
)
def test_invalid_rental_listing_is_rejected(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        make(**overrides)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("1500", 1500), (1500, 1500), ("за домовленістю", None), (None, None)],
)
def test_price_is_parsed(raw: int | None, expected: int | None) -> None:
    assert RentalListingIn(title="T1", company="Acme", price=raw).price == expected


def test_parse_all_is_lazy() -> None:
    row = {"title": "T1", "company": "C1", "price": 15000, "city": "Odesa"}
    consumed = 0

    def endless() -> Any:
        nonlocal consumed
        while True:
            consumed += 1
            yield row

    stats = PipelineStats()
    taken = list(islice(parse_all(endless(), stats), 3))

    assert len(taken) == 3
    assert consumed == 3


@pytest.mark.parametrize(
    ("price", "expected"),
    [(None, False), (15000, False), (29990, False), (31000, True), (90000, True)],
)
def test_is_elite_real_estate(price: int | None, expected: bool) -> None:
    assert make(price=price).is_elite_real_estate is expected


def test_malformed_line_is_skipped_and_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "broken.jsonl"
    path.write_text('{"a": 1}\n{not json}\n{"a": 2}\n', encoding="utf-8")
    caplog.set_level(logging.DEBUG, logger="onelease.sources.jsonl")
    rows = list(JsonlSource(path).read())
    assert rows == [{"a": 1}, {"a": 2}]
    assert "skip malformed line 2" in caplog.text


def test_missing_file_exits_with_code_1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["onelease", str(tmp_path / "no.jsonl")])
    with pytest.raises(SystemExit) as exc:
        main()

    assert exc.value.code == 1


def test_flag_beats_environment(jsonl_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Пріоритет: аргумент командного рядка > змінна середовища > .env."""
    levels: list[str] = []
    monkeypatch.setattr("onelease.cli.setup", levels.append)
    monkeypatch.setenv("LOG_LEVEL", "ERROR")
    monkeypatch.setattr("sys.argv", ["onelease", str(jsonl_file), "--log-level", "DEBUG"])

    main()

    assert levels == ["DEBUG"]
