"""Досліди зі сховищем. Запуск: python scripts/storage_experiments.py data/onelease.db"""

import sqlite3
import statistics
import sys
import tempfile
import time
from pathlib import Path

from onelease.domain.models import RentalListing
from onelease.storage.db import make_engine, make_session_factory
from onelease.storage.models import Base
from onelease.storage.repository import SqlRentalListingRepository

ROWS = 20_000
REPEATS = 20


def timed(con: sqlite3.Connection, sql: str, value: str) -> tuple[float, int]:
    times: list[float] = []
    found = 0
    for _ in range(REPEATS):
        start = time.perf_counter()
        found = len(con.execute(sql, (value,)).fetchall())
        times.append((time.perf_counter() - start) * 1000)
    return statistics.median(times), found


def plan(con: sqlite3.Connection, sql: str, value: str) -> str:
    rows = con.execute("EXPLAIN QUERY PLAN " + sql, (value,)).fetchall()
    return "; ".join(str(r[3]) for r in rows)


def experiment_index(db: Path) -> str:
    # Копія таблиці без жодних індексів, щоб "до" було чесним.
    copy = Path(tempfile.mkdtemp()) / "copy.db"
    con = sqlite3.connect(copy)
    con.execute("ATTACH ? AS src", (str(db),))
    con.execute(
        "CREATE TABLE listings AS SELECT title, company, price, city FROM src.rental_listings"
    )
    con.commit()
    con.execute("DETACH src")

    total = con.execute("SELECT count(*) FROM listings").fetchone()[0]
    picks = {
        "city": con.execute(
            "SELECT city FROM listings GROUP BY city ORDER BY count(*) DESC LIMIT 1"
        ).fetchone()[0],
        "title": con.execute(
            "SELECT title FROM listings GROUP BY title ORDER BY count(*) ASC LIMIT 1"
        ).fetchone()[0],
    }
    out = [
        "## Дослід 1. Вплив індексу",
        "",
        f"Таблиця: {total} рядків. Час: медіана з {REPEATS} запусків, мс.",
        "",
        "| Стовпець | Різних значень | Рядків у відповіді | Без індексу, мс | З індексом, мс | Прискорення |",
        "|---|---|---|---|---|---|",
    ]
    plans: list[str] = []
    for col, value in picks.items():
        sql = f"SELECT * FROM listings WHERE {col} = ?"
        distinct = con.execute(f"SELECT count(DISTINCT {col}) FROM listings").fetchone()[0]
        before, found = timed(con, sql, value)
        plan_before = plan(con, sql, value)
        con.execute(f"CREATE INDEX ix_{col} ON listings({col})")
        con.commit()
        after, _ = timed(con, sql, value)
        plan_after = plan(con, sql, value)
        out.append(
            f"| {col} | {distinct} | {found} | {before:.2f} | {after:.2f} | ×{before / after:.1f} |"
        )
        plans.append(
            f"**{col}** (`{sql}`, значення `{value}`)\n\n"
            f"- до: `{plan_before}`\n- після: `{plan_after}`\n"
        )
    con.close()
    return "\n".join(out) + "\n\n### EXPLAIN QUERY PLAN\n\n" + "\n".join(plans)


def _items(n: int) -> list[RentalListing]:
    return [
        RentalListing(title=f"bench {i}", company="bench", price=100 + i, city=f"City {i % 50}")
        for i in range(n)
    ]


def _run_insert(per_row_commit: bool) -> float:
    path = Path(tempfile.mkdtemp()) / "bench.db"
    engine = make_engine(path)
    Base.metadata.create_all(engine)
    session = make_session_factory(engine)()
    repo = SqlRentalListingRepository(session)
    items = _items(ROWS)
    start = time.perf_counter()
    if per_row_commit:
        for item in items:
            repo.add_many([item])
            session.commit()
    else:
        repo.add_many(items)
        session.commit()
    elapsed = time.perf_counter() - start
    session.close()
    engine.dispose()
    return elapsed


def experiment_transaction() -> str:
    each = _run_insert(per_row_commit=True)
    once = _run_insert(per_row_commit=False)
    return "\n".join(
        [
            "## Дослід 2. Вплив межі транзакції",
            "",
            f"Записано {ROWS} рядків у порожню базу.",
            "",
            "| Варіант | Час, с | Рядків/с |",
            "|---|---|---|",
            f"| Коміт після кожного рядка | {each:.2f} | {ROWS / each:.0f} |",
            f"| Один коміт наприкінці | {once:.2f} | {ROWS / once:.0f} |",
            "",
            f"Різниця: ×{each / once:.0f}.",
        ]
    )


def main() -> None:
    db = Path(sys.argv[1])
    text = "# STORAGE\n\n" + experiment_index(db) + "\n" + experiment_transaction() + "\n"
    Path("STORAGE.md").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
