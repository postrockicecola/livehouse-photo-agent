"""The Go-embedded schema file must already contain everything the Python migrations add.

Go ingest (``cmd/ingest``) creates ``luma_brain.db`` from ``luma_brain_schema.sql`` alone; Python
then runs additive migrations. If a migration adds a table/column/index that the SQL file lacks,
Go-created DBs drift until Python touches them.
"""
from __future__ import annotations

import sqlite3

from utils import luma_brain


def _schema(conn: sqlite3.Connection) -> tuple[dict[str, list[tuple]], set[str]]:
    tables = {
        name: [tuple(r)[1:6] for r in conn.execute(f"PRAGMA table_info({name})")]
        for (name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    indexes = {
        name
        for (name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'"
        )
    }
    return tables, indexes


def test_migrations_are_noops_on_a_db_created_from_the_sql_file() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(luma_brain._SCHEMA_SQL.read_text(encoding="utf-8"))
        before = _schema(conn)
        for migrate in luma_brain._MIGRATIONS:
            migrate(conn)
        conn.commit()
        after = _schema(conn)
    finally:
        conn.close()

    added_tables = sorted(set(after[0]) - set(before[0]))
    added_columns = {
        t: [c[0] for c in after[0][t] if c not in before[0].get(t, [])]
        for t in after[0]
        if t in before[0] and after[0][t] != before[0][t]
    }
    added_indexes = sorted(after[1] - before[1])
    assert not added_tables and not added_columns and not added_indexes, (
        "Add these to cmd/ingest/luma_brain_schema.sql: "
        f"tables={added_tables} columns={added_columns} indexes={added_indexes}"
    )
