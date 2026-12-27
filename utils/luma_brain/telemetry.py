"""Dashboard roll-ups, runtime snapshots and infra metric samples."""
from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from utils.luma_brain.db import brain_db_path
from utils.luma_brain.states import (
    _DEFAULT_JOB_NAMESPACE,
    _DEFAULT_PROJECT_KEY,
    _coalesce_job_scope,
    _jobs_scope_sql_fragment,
)


def collect_brain_dashboard(
    conn: sqlite3.Connection,
    *,
    sessions_limit: int = 25,
    photos_limit: int = 50,
) -> dict[str, Any]:
    """
    Operator snapshot of the SQLite ledger (sessions / photos + table counts).

    Complements ``GET /api/infra/metrics`` (jobs/workers focus). Photos ``status`` is ingest/outcome only.
    """
    sessions_limit = max(1, min(int(sessions_limit), 200))
    photos_limit = max(1, min(int(photos_limit), 500))

    table_counts: dict[str, int] = {}
    for row in conn.execute(
        """
        SELECT name FROM sqlite_master
        WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
        ORDER BY name ASC
        """
    ):
        name = str(row[0])
        n = conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
        table_counts[name] = int(n)

    photos_by_status = {
        str(r[0]): int(r[1])
        for r in conn.execute("SELECT status, COUNT(*) FROM photos GROUP BY status ORDER BY status")
    }

    session_rows = conn.execute(
        """
        SELECT
          s.id,
          s.session_key,
          s.device_id,
          s.archive_root,
          s.previews_dir,
          s.photo_count,
          s.started_at,
          s.closed_at,
          COALESCE(SUM(CASE WHEN p.status = 'INGESTED' THEN 1 ELSE 0 END), 0) AS photos_ingested,
          COALESCE(SUM(CASE WHEN p.status = 'ANALYZED' THEN 1 ELSE 0 END), 0) AS photos_analyzed,
          COALESCE(SUM(CASE WHEN p.status = 'ANALYZING' THEN 1 ELSE 0 END), 0) AS photos_analyzing,
          COALESCE(SUM(CASE WHEN p.status = 'NEW' THEN 1 ELSE 0 END), 0) AS photos_new,
          COUNT(p.id) AS photos_linked
        FROM sessions s
        LEFT JOIN photos p ON p.session_id = s.id
        GROUP BY s.id
        ORDER BY s.started_at DESC
        LIMIT ?
        """,
        (sessions_limit,),
    ).fetchall()

    sessions: list[dict[str, Any]] = []
    for r in session_rows:
        sessions.append(
            {
                "id": int(r["id"]),
                "session_key": str(r["session_key"]),
                "device_id": str(r["device_id"] or ""),
                "archive_root": str(r["archive_root"]),
                "previews_dir": str(r["previews_dir"]),
                "photo_count": int(r["photo_count"] or 0),
                "started_at": int(r["started_at"]),
                "closed_at": int(r["closed_at"]) if r["closed_at"] is not None else None,
                "photos_ingested": int(r["photos_ingested"]),
                "photos_analyzed": int(r["photos_analyzed"]),
                "photos_analyzing": int(r["photos_analyzing"]),
                "photos_new": int(r["photos_new"]),
                "photos_linked": int(r["photos_linked"]),
            }
        )

    photo_rows = conn.execute(
        """
        SELECT
          p.id,
          p.file_hash,
          p.file_path,
          p.status,
          p.device_id,
          p.session_id,
          p.created_at,
          p.updated_at,
          s.session_key
        FROM photos p
        LEFT JOIN sessions s ON s.id = p.session_id
        ORDER BY COALESCE(p.updated_at, p.created_at) DESC, p.id DESC
        LIMIT ?
        """,
        (photos_limit,),
    ).fetchall()

    photos: list[dict[str, Any]] = []
    for r in photo_rows:
        photos.append(
            {
                "id": int(r["id"]),
                "file_hash": str(r["file_hash"]),
                "file_path": str(r["file_path"]),
                "status": str(r["status"]),
                "device_id": str(r["device_id"] or ""),
                "session_id": int(r["session_id"]) if r["session_id"] is not None else None,
                "session_key": str(r["session_key"]) if r["session_key"] is not None else None,
                "created_at": int(r["created_at"]),
                "updated_at": int(r["updated_at"]) if r["updated_at"] is not None else None,
            }
        )

    jobs_by_type = {
        str(r[0]): int(r[1])
        for r in conn.execute(
            "SELECT job_type, COUNT(*) FROM jobs GROUP BY job_type ORDER BY COUNT(*) DESC"
        )
    }

    return {
        "db_path": str(brain_db_path()),
        "table_counts": table_counts,
        "photos_by_status": photos_by_status,
        "jobs_by_type": jobs_by_type,
        "sessions": sessions,
        "photos": photos,
        "limits": {"sessions": sessions_limit, "photos": photos_limit},
    }


def upsert_infra_runtime_snapshot(
    conn: sqlite3.Connection,
    *,
    source: str,
    component: str,
    payload: dict[str, Any],
) -> None:
    """Replace-or-insert a component-local JSON blob for cross-process metrics (best-effort)."""
    now = int(time.time())
    blob = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            """
            INSERT INTO infra_runtime_snapshots (source, component, payload_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(source, component) DO UPDATE SET
              payload_json = excluded.payload_json,
              updated_at = excluded.updated_at
            """,
            (str(source), str(component), blob, now),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def list_infra_runtime_snapshots(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Latest persisted runtime metrics keyed by (``source``, ``component``)."""
    rows = conn.execute(
        """
        SELECT source, component, payload_json, updated_at
        FROM infra_runtime_snapshots
        ORDER BY component ASC, source ASC
        """
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        raw = r["payload_json"]
        try:
            payload = json.loads(str(raw)) if raw else {}
        except json.JSONDecodeError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {"value": payload}
        out.append(
            {
                "source": str(r["source"]),
                "component": str(r["component"]),
                "payload": payload,
                "updated_at": int(r["updated_at"]),
            }
        )
    return out


def record_infra_metric_sample(
    conn: sqlite3.Connection,
    *,
    payload: dict[str, Any],
    min_interval_sec: int = 5,
    retain_sec: int = 7 * 86400,
) -> bool:
    """
    Append a compact control-plane time-series sample (best-effort, throttled + pruned).

    Throttled so callers can fire it from a read endpoint without table bloat: skips the
    write when the newest row is younger than ``min_interval_sec``. Prunes rows older than
    ``retain_sec``. Returns ``True`` when a row was inserted.
    """
    now = int(time.time())
    blob = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    conn.execute("BEGIN IMMEDIATE")
    try:
        last = conn.execute("SELECT ts FROM infra_metric_samples ORDER BY ts DESC LIMIT 1").fetchone()
        if last is not None and (now - int(last["ts"])) < max(1, int(min_interval_sec)):
            conn.rollback()
            return False
        conn.execute("INSERT INTO infra_metric_samples (ts, payload_json) VALUES (?, ?)", (now, blob))
        if retain_sec > 0:
            conn.execute("DELETE FROM infra_metric_samples WHERE ts < ?", (now - int(retain_sec),))
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise


def list_infra_metric_samples(
    conn: sqlite3.Connection,
    *,
    since_sec: int | None = None,
    limit: int = 240,
) -> list[dict[str, Any]]:
    """Recent control-plane samples (oldest first) for sparklines / trend seeding."""
    limit = max(1, min(int(limit), 2000))
    args: list[Any] = []
    where = ""
    if since_sec is not None:
        where = "WHERE ts >= ?"
        args.append(int(since_sec))
    rows = conn.execute(
        f"SELECT ts, payload_json FROM infra_metric_samples {where} ORDER BY ts DESC LIMIT ?",
        (*args, limit),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in reversed(rows):
        raw = r["payload_json"]
        try:
            payload = json.loads(str(raw)) if raw else {}
        except json.JSONDecodeError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        out.append({"ts": int(r["ts"]), **payload})
    return out


def gather_provider_dispatch_signals(
    conn: sqlite3.Connection,
    *,
    finished_window_seconds: int = 3600,
    namespace: str | None = None,
    project_key: str | None = None,
) -> dict[str, Any]:
    """
    SQLite-side signals for provider-aware dispatch (complements in-process ``infra.metrics``).

    - ``inflight_by_provider``: jobs in active pipeline statuses, grouped by normalized provider key
    - ``finished_stats_by_provider``: jobs with ``finished_at`` in the window (throughput proxy)

    Optional ``namespace`` / ``project_key`` restrict aggregates to one platform scope (omit both for global).
    """
    now = int(time.time())
    win = max(60, int(finished_window_seconds))
    cutoff = now - win
    scope_frag, scope_args = _jobs_scope_sql_fragment(namespace, project_key, table_alias=None)
    inflight_rows = conn.execute(
        f"""
        SELECT COALESCE(NULLIF(TRIM(provider), ''), '_default') AS p, COUNT(*) AS c
        FROM jobs
        WHERE status IN ('CLAIMED', 'PREPROCESSING', 'INFERENCING', 'POSTPROCESSING')
          {scope_frag}
        GROUP BY 1
        """,
        tuple(scope_args),
    ).fetchall()
    inflight_by_provider = {str(r["p"]): int(r["c"]) for r in inflight_rows}
    fin_rows = conn.execute(
        f"""
        SELECT COALESCE(NULLIF(TRIM(provider), ''), '_default') AS p,
          COUNT(*) AS n,
          SUM(CASE WHEN status = 'SUCCEEDED' THEN 1 ELSE 0 END) AS succeeded,
          SUM(CASE WHEN status IN ('FAILED_PERMANENT', 'DEAD_LETTERED', 'CANCELLED') THEN 1 ELSE 0 END)
            AS failed_terminal,
          AVG(CASE WHEN COALESCE(inference_ms, 0) > 0 THEN inference_ms ELSE NULL END) AS avg_inference_ms,
          AVG(CASE WHEN COALESCE(total_latency_ms, 0) > 0 THEN total_latency_ms ELSE NULL END) AS avg_total_ms
        FROM jobs
        WHERE finished_at IS NOT NULL AND finished_at >= ?
          {scope_frag}
        GROUP BY 1
        """,
        (cutoff, *scope_args),
    ).fetchall()
    finished_stats_by_provider: dict[str, Any] = {}
    for r in fin_rows:
        pk = str(r["p"])
        ai = r["avg_inference_ms"]
        at = r["avg_total_ms"]
        finished_stats_by_provider[pk] = {
            "n": int(r["n"] or 0),
            "succeeded": int(r["succeeded"] or 0),
            "failed_terminal": int(r["failed_terminal"] or 0),
            "avg_inference_ms": float(ai) if ai is not None else None,
            "avg_total_latency_ms": float(at) if at is not None else None,
        }
    out: dict[str, Any] = {
        "now": now,
        "finished_window_seconds": win,
        "finished_since_unix": cutoff,
        "inflight_by_provider": inflight_by_provider,
        "finished_stats_by_provider": finished_stats_by_provider,
    }
    if namespace is not None or project_key is not None:
        out["scope_filter"] = {
            "namespace": _coalesce_job_scope(namespace, default=_DEFAULT_JOB_NAMESPACE)
            if namespace is not None
            else None,
            "project_key": _coalesce_job_scope(project_key, default=_DEFAULT_PROJECT_KEY)
            if project_key is not None
            else None,
        }
    return out
