"""Database location, schema bootstrap, additive migrations and connections."""
from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_DB = _REPO_ROOT / "luma_brain.db"
_SCHEMA_SQL = _REPO_ROOT / "cmd" / "ingest" / "luma_brain_schema.sql"


def brain_db_path() -> Path:
    raw = os.environ.get("LUMA_BRAIN_DB", str(_DEFAULT_DB))
    return Path(raw).expanduser().resolve()


def _migrate_brain_schema(conn: sqlite3.Connection) -> None:
    """Apply additive SQLite migrations (existing DBs may predate new columns)."""
    cur = conn.execute("PRAGMA table_info(jobs)")
    cols = {str(r[1]) for r in cur.fetchall()}
    if "payload_json" not in cols:
        conn.execute("ALTER TABLE jobs ADD COLUMN payload_json TEXT")
    for name, decl in (
        ("root_job_id", "INTEGER"),
        ("parent_job_id", "INTEGER"),
        ("stage_name", "TEXT"),
        ("stage_order", "INTEGER"),
        ("depends_on_job_id", "INTEGER"),
        ("is_stage", "INTEGER DEFAULT 0"),
        ("namespace", "TEXT NOT NULL DEFAULT 'default'"),
        ("project_key", "TEXT NOT NULL DEFAULT 'default'"),
        # Bumped on claim and stuck-requeue so a zombie writer cannot win after requeue.
        ("claim_generation", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if name not in cols:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {decl}")
            cols.add(name)
    if "namespace" in cols and "project_key" in cols:
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_jobs_namespace_project ON jobs(namespace, project_key)"
        )
    conn.commit()


def _migrate_model_runs_schema(conn: sqlite3.Connection) -> None:
    """Add inference-ledger columns to ``model_runs`` (older DBs)."""
    t = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='model_runs' LIMIT 1"
    ).fetchone()
    if t is None:
        return
    cur = conn.execute("PRAGMA table_info(model_runs)")
    cols = {str(r[1]) for r in cur.fetchall()}
    for name, decl in (
        ("primary_provider", "TEXT"),
        ("fallback_provider", "TEXT"),
        ("primary_model", "TEXT"),
        ("final_model", "TEXT"),
        ("end_to_end_latency_ms", "INTEGER"),
        ("provider_latency_ms", "INTEGER"),
        ("fallback_used", "INTEGER NOT NULL DEFAULT 0"),
        ("error_type", "TEXT"),
        ("prompt_length", "INTEGER"),
        ("response_length", "INTEGER"),
        ("prompt_tokens", "INTEGER"),
        ("completion_tokens", "INTEGER"),
        ("total_tokens", "INTEGER"),
        ("outcome_attribution", "TEXT"),
    ):
        if name not in cols:
            conn.execute(f"ALTER TABLE model_runs ADD COLUMN {name} {decl}")
            cols.add(name)
    conn.commit()


def _migrate_model_run_attempts_table(conn: sqlite3.Connection) -> None:
    """Ensure attempt-level ledger table exists (older DBs)."""
    t = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='model_run_attempts' LIMIT 1"
    ).fetchone()
    if t is not None:
        cols = {
            str(r["name"])
            for r in conn.execute("PRAGMA table_info(model_run_attempts)").fetchall()
        }
        for name in ("endpoint", "fallback_reason"):
            if name not in cols:
                conn.execute(f"ALTER TABLE model_run_attempts ADD COLUMN {name} TEXT")
        conn.commit()
        return
    conn.execute(
        """
        CREATE TABLE model_run_attempts (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          model_run_id INTEGER NOT NULL REFERENCES model_runs(id) ON DELETE CASCADE,
          seq INTEGER NOT NULL,
          role TEXT NOT NULL CHECK (role IN ('primary', 'fallback')),
          provider_id TEXT NOT NULL,
          model_name TEXT,
          latency_ms INTEGER NOT NULL,
          ok INTEGER NOT NULL CHECK (ok IN (0, 1)),
          error_type TEXT,
          error_message TEXT,
          primary_skipped INTEGER NOT NULL DEFAULT 0 CHECK (primary_skipped IN (0, 1)),
          endpoint TEXT,
          fallback_reason TEXT,
          created_at INTEGER NOT NULL DEFAULT (strftime('%s','now')),
          UNIQUE(model_run_id, seq)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_model_run_attempts_run_seq ON model_run_attempts(model_run_id, seq)"
    )
    conn.commit()


def _migrate_artifacts_schema(conn: sqlite3.Connection) -> None:
    """Ensure ``artifacts`` registry exists (DBs created before registry addition)."""
    t = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='artifacts' LIMIT 1"
    ).fetchone()
    if t is None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS artifacts (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
              kind TEXT NOT NULL,
              path TEXT NOT NULL,
              generated_at INTEGER NOT NULL,
              metadata_json TEXT,
              is_primary INTEGER NOT NULL DEFAULT 0 CHECK (is_primary IN (0, 1)),
              stage TEXT,
              source TEXT,
              job_event_id INTEGER REFERENCES job_events(id) ON DELETE SET NULL,
              created_at INTEGER NOT NULL DEFAULT (strftime('%s','now')),
              content_digest TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_artifacts_job_kind ON artifacts(job_id, kind)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_artifacts_job_generated ON artifacts(job_id, generated_at ASC)"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_artifacts_kind ON artifacts(kind)")
        conn.commit()
        return
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(artifacts)").fetchall()}
    if "content_digest" not in cols:
        conn.execute("ALTER TABLE artifacts ADD COLUMN content_digest TEXT")
        conn.commit()


def _migrate_infra_runtime_snapshots_table(conn: sqlite3.Connection) -> None:
    """Ensure optional infra runtime snapshot table exists (older DBs)."""
    t = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='infra_runtime_snapshots' LIMIT 1"
    ).fetchone()
    if t is not None:
        return
    conn.execute(
        """
        CREATE TABLE infra_runtime_snapshots (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          source TEXT NOT NULL,
          component TEXT NOT NULL,
          payload_json TEXT NOT NULL,
          updated_at INTEGER NOT NULL DEFAULT (strftime('%s','now')),
          UNIQUE(source, component)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_infra_runtime_snapshots_component "
        "ON infra_runtime_snapshots(component, updated_at DESC)"
    )
    conn.commit()


def _migrate_photo_embeddings_table(conn: sqlite3.Connection) -> None:
    """Ensure ``photo_embeddings`` vector index exists (DBs created before embedding support)."""
    t = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='photo_embeddings' LIMIT 1"
    ).fetchone()
    if t is not None:
        return
    conn.execute(
        """
        CREATE TABLE photo_embeddings (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
          model_name TEXT NOT NULL,
          vector BLOB NOT NULL,
          dim INTEGER NOT NULL,
          created_at INTEGER NOT NULL DEFAULT (strftime('%s', 'now')),
          UNIQUE(photo_id, model_name)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_photo_embeddings_model "
        "ON photo_embeddings(model_name, photo_id)"
    )
    conn.commit()


def _migrate_infra_metric_samples_table(conn: sqlite3.Connection) -> None:
    """Ensure the rolling control-plane time-series table exists (older DBs)."""
    t = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='infra_metric_samples' LIMIT 1"
    ).fetchone()
    if t is not None:
        return
    conn.execute(
        """
        CREATE TABLE infra_metric_samples (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          ts INTEGER NOT NULL,
          payload_json TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_infra_metric_samples_ts ON infra_metric_samples(ts DESC)"
    )
    conn.commit()


def coerce_positive_job_id(value: Any) -> int | None:
    """Return a positive SQLite ``jobs.id`` for ledger writes, or ``None`` if absent/invalid.

    Treats non-positive integers, non-numeric values, and booleans as absent so callers do not
    hit ``FOREIGN KEY`` failures (e.g. legacy ``job_id=0`` placeholders).
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    try:
        i = int(value)
    except (TypeError, ValueError):
        return None
    if i <= 0:
        return None
    return i


_SCHEMA_INIT_LOCK = threading.Lock()
_SCHEMA_INITIALIZED: set[str] = set()


# Additive migrations for DBs created before a column/table existed. Anything they add must
# also be in ``cmd/ingest/luma_brain_schema.sql`` (Go ingest creates DBs from that file alone);
# ``tests/test_brain_schema_sync.py`` enforces it.
_MIGRATIONS = (
    _migrate_brain_schema,
    _migrate_model_runs_schema,
    _migrate_model_run_attempts_table,
    _migrate_artifacts_schema,
    _migrate_infra_runtime_snapshots_table,
    _migrate_infra_metric_samples_table,
    _migrate_photo_embeddings_table,
)


def _ensure_brain_schema(conn: sqlite3.Connection, abs_db_path: str) -> None:
    """Apply SQL schema + additive migrations once per process per DB file path."""
    with _SCHEMA_INIT_LOCK:
        if abs_db_path in _SCHEMA_INITIALIZED:
            return
        if _SCHEMA_SQL.is_file():
            conn.executescript(_SCHEMA_SQL.read_text(encoding="utf-8"))
            conn.commit()
        for migrate in _MIGRATIONS:
            migrate(conn)
        _SCHEMA_INITIALIZED.add(abs_db_path)


def brain_connect() -> sqlite3.Connection:
    path = brain_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    abs_path = str(path.resolve())
    conn = sqlite3.connect(abs_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=8000")
    _ensure_brain_schema(conn, abs_path)
    return conn
