import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest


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
