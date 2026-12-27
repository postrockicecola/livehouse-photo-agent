"""Create, seed, query and annotate ``jobs`` / ``job_events`` rows."""
from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from utils.luma_brain.states import (
    _DEFAULT_JOB_NAMESPACE,
    _DEFAULT_PROJECT_KEY,
    _RUNNABLE_JOB_STATUSES,
    _coalesce_job_scope,
    _jobs_scope_sql_fragment,
    _sql_dependency_satisfied,
    _status_placeholders,
)


def finalize_analyzed(conn: sqlite3.Connection, session_ids: list[int]) -> None:
    """
    Outcome ledger: mark photos ``ANALYZED`` after a successful analysis job.

    Updates rows still awaiting outcome (``INGESTED``). Includes legacy ``ANALYZING`` rows so old DBs
    converge without relying on photo status for executor control.
    """
    if not session_ids:
        return
    now = int(time.time())
    qm = ",".join("?" * len(session_ids))
    conn.execute(
        f"UPDATE photos SET status = 'ANALYZED', updated_at = ? "
        f"WHERE session_id IN ({qm}) AND status IN ('INGESTED', 'ANALYZING')",
        (now, *session_ids),
    )
    conn.commit()


def append_job_event(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    from_status: str | None = None,
    to_status: str | None = None,
    message: str | None = None,
    payload: dict[str, Any] | None = None,
) -> int:
    """Append one job lifecycle event and return event id."""
    payload_json = json.dumps(payload, ensure_ascii=False) if payload is not None else None
    cur = conn.execute(
        """
        INSERT INTO job_events (job_id, from_status, to_status, created_at, message, payload_json)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (job_id, from_status, to_status, int(time.time()), message, payload_json),
    )
    return int(cur.lastrowid)


def create_job(
    conn: sqlite3.Connection,
    *,
    job_type: str,
    session_id: int | None = None,
    photo_id: int | None = None,
    priority: int = 0,
    max_attempts: int = 3,
    provider: str | None = None,
    model_name: str | None = None,
    trace_id: str | None = None,
    payload: dict[str, Any] | None = None,
    root_job_id: int | None = None,
    parent_job_id: int | None = None,
    stage_name: str | None = None,
    stage_order: int | None = None,
    depends_on_job_id: int | None = None,
    is_stage: int = 0,
    namespace: str | None = None,
    project_key: str | None = None,
) -> int:
    """Create one QUEUED job row and emit initial job_event (single source of truth for runnable work)."""
    now = int(time.time())
    ns = _coalesce_job_scope(namespace, default=_DEFAULT_JOB_NAMESPACE)
    proj = _coalesce_job_scope(project_key, default=_DEFAULT_PROJECT_KEY)
    payload_json = json.dumps(payload, ensure_ascii=False) if payload is not None else None
    conn.execute("BEGIN IMMEDIATE")
    try:
        cur = conn.execute(
            """
            INSERT INTO jobs (
                job_type, session_id, photo_id, status, priority, attempt, max_attempts,
                provider, model_name, fallback_used, enqueued_at, created_at, updated_at, trace_id,
                payload_json,
                root_job_id, parent_job_id, stage_name, stage_order, depends_on_job_id, is_stage,
                namespace, project_key
            ) VALUES (?, ?, ?, 'QUEUED', ?, 0, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_type,
                session_id,
                photo_id,
                priority,
                max_attempts,
                provider,
                model_name,
                now,
                now,
                now,
                trace_id,
                payload_json,
                root_job_id,
                parent_job_id,
                stage_name,
                stage_order,
                depends_on_job_id,
                is_stage,
                ns,
                proj,
            ),
        )
        job_id = int(cur.lastrowid)
        ev_payload: dict[str, Any] = {"priority": priority, "max_attempts": max_attempts}
        if payload is not None:
            ev_payload["payload_keys"] = sorted(payload.keys())
        append_job_event(
            conn,
            job_id=job_id,
            to_status="QUEUED",
            message="job enqueued",
            payload=ev_payload,
        )
        conn.commit()
        return job_id
    except Exception:
        conn.rollback()
        raise


def analyze_path_job_payload(
    *,
    source_dir: str,
    config_path: str = "configs/livehouse.yaml",
    max_workers: int | None = None,
    enable_checkpoint: bool = True,
    force_full_rerun: bool = False,
    score_all_images: bool = False,
    analysis_mode: str = "livehouse",
) -> dict[str, Any]:
    """Canonical ANALYZE_PATH dict stored in ``jobs.payload_json`` (read by ``tasks.run_job``)."""
    analysis_mode = str(analysis_mode or "livehouse").strip().lower()
    if analysis_mode not in {"livehouse", "lifestyle"}:
        raise ValueError(f"unsupported analysis_mode: {analysis_mode}")
    if analysis_mode == "lifestyle":
        score_all_images = True
        enable_checkpoint = False
    if force_full_rerun or score_all_images:
        enable_checkpoint = False
    return {
        "source_dir": source_dir,
        "config_path": config_path,
        "max_workers": max_workers,
        "enable_checkpoint": enable_checkpoint,
        "force_full_rerun": bool(force_full_rerun),
        "score_all_images": bool(score_all_images),
        "analysis_mode": analysis_mode,
    }


def create_analyze_path_job(
    conn: sqlite3.Connection,
    *,
    source_dir: str,
    config_path: str = "configs/livehouse.yaml",
    max_workers: int | None = None,
    enable_checkpoint: bool = True,
    force_full_rerun: bool = False,
    score_all_images: bool = False,
    analysis_mode: str = "livehouse",
    trace_id: str | None = None,
    namespace: str | None = None,
    project_key: str | None = None,
) -> int:
    """Insert QUEUED ``ANALYZE_PATH`` job; API layer should call this synchronously before dispatching Celery."""
    payload = analyze_path_job_payload(
        source_dir=source_dir,
        config_path=config_path,
        max_workers=max_workers,
        enable_checkpoint=enable_checkpoint,
        force_full_rerun=force_full_rerun,
        score_all_images=score_all_images,
        analysis_mode=analysis_mode,
    )
    return create_job(
        conn,
        job_type="ANALYZE_PATH",
        session_id=None,
        trace_id=trace_id,
        payload=payload,
        namespace=namespace,
        project_key=project_key,
    )


def patch_job_payload(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    patch: dict[str, Any],
) -> None:
    """Shallow-merge patch into jobs.payload_json (executor hints); does not emit job_events (batch-safe)."""
    if not patch:
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT payload_json FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise ValueError(f"job id not found: {job_id}")
        base: dict[str, Any] = {}
        raw = row["payload_json"]
        if raw:
            loaded = json.loads(raw)
            if isinstance(loaded, dict):
                base = loaded
        base.update(patch)
        conn.execute(
            "UPDATE jobs SET payload_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(base, ensure_ascii=False), int(time.time()), job_id),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def seed_analyze_session_jobs(
    conn: sqlite3.Connection,
    *,
    job_type: str = "ANALYZE_SESSION",
    limit: int = 200,
    trace_id: str | None = None,
) -> dict[str, Any]:
    """
    Ensure one runnable job per session that still has photos pending analysis *outcome*.

    Candidate discovery uses ``photos.status = 'INGESTED'`` (ingest complete, not yet ``ANALYZED``).
    That is ledger/outcome semantics — not executor state. Duplicate runnable jobs are skipped by
    querying ``jobs`` for an active/retryable row per session.

    """
    created_ids: list[int] = []
    skipped_sessions: list[int] = []
    now = int(time.time())
    conn.execute("BEGIN IMMEDIATE")
    try:
        rows = conn.execute(
            """
            SELECT DISTINCT p.session_id
            FROM photos p
            WHERE p.status = 'INGESTED'
              AND p.session_id IS NOT NULL
            ORDER BY p.session_id ASC
            LIMIT ?
            """,
            (max(1, limit),),
        ).fetchall()
        session_ids = [int(r["session_id"]) for r in rows]
        for sid in session_ids:
            existing = conn.execute(
                """
                SELECT id
                FROM jobs
                WHERE job_type = ?
                  AND session_id = ?
                  AND status IN (
                    'QUEUED','CLAIMED','PREPROCESSING','INFERENCING',
                    'POSTPROCESSING','FAILED_RETRYABLE'
                  )
                LIMIT 1
                """,
                (job_type, sid),
            ).fetchone()
            if existing is not None:
                skipped_sessions.append(sid)
                continue
            cur = conn.execute(
                """
                INSERT INTO jobs (
                    job_type, session_id, status, attempt, max_attempts,
                    enqueued_at, created_at, updated_at, trace_id
                ) VALUES (?, ?, 'QUEUED', 0, 3, ?, ?, ?, ?)
                """,
                (job_type, sid, now, now, now, trace_id),
            )
            job_id = int(cur.lastrowid)
            append_job_event(
                conn,
                job_id=job_id,
                to_status="QUEUED",
                message="job enqueued",
                payload={"priority": 0, "max_attempts": 3},
            )
            created_ids.append(job_id)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {
        "ok": True,
        "job_type": job_type,
        "candidate_sessions": len(session_ids),
        "created_jobs": len(created_ids),
        "created_job_ids": created_ids,
        "skipped_sessions": skipped_sessions,
    }


def list_runnable_analyze_jobs_for_ingested_sessions(
    conn: sqlite3.Connection,
    *,
    job_type: str = "ANALYZE_SESSION",
    limit: int = 200,
    namespace: str | None = None,
    project_key: str | None = None,
) -> list[int]:
    """
    Runnable ``ANALYZE_SESSION`` job ids for Celery dispatch (after :func:`seed_analyze_session_jobs`).

    **Dispatch SSOT:** filters ``jobs`` only (status + dependency gate). Does **not** re-check
    ``photos.status`` — executor eligibility is purely the job row. Historical name retained for imports.

    **Stale jobs:** a ``QUEUED`` row may still run if ``photos`` were manually marked ``ANALYZED``;
    operators should cancel or complete such jobs via infra APIs if needed.
    """
    runnable_qm = _status_placeholders(_RUNNABLE_JOB_STATUSES)
    scope_frag, scope_args = _jobs_scope_sql_fragment(namespace, project_key, table_alias="j")
    now = int(time.time())
    rows = conn.execute(
        f"""
        SELECT DISTINCT j.id
        FROM jobs j
        WHERE j.job_type = ?
          AND j.status IN ({runnable_qm})
          AND j.session_id IS NOT NULL
          AND (
            j.status != 'FAILED_RETRYABLE'
            OR COALESCE(j.updated_at, 0) <= ? - (
              CASE
                WHEN j.attempt <= 1 THEN 5
                WHEN j.attempt = 2 THEN 15
                WHEN j.attempt = 3 THEN 45
                ELSE 300
              END + (j.id % 7)
            )
          )
          AND (j.depends_on_job_id IS NULL OR (
            SELECT d.status FROM jobs d WHERE d.id = j.depends_on_job_id
          ) = 'SUCCEEDED')
          {scope_frag}
        ORDER BY j.enqueued_at ASC, j.id ASC
        LIMIT ?
        """,
        (job_type, *_RUNNABLE_JOB_STATUSES, now, *scope_args, max(1, limit)),
    ).fetchall()
    return [int(r[0]) for r in rows]


def list_runnable_job_ids_for_dispatch(
    conn: sqlite3.Connection,
    *,
    limit: int = 500,
    namespace: str | None = None,
    project_key: str | None = None,
) -> list[int]:
    """
    Runnable ``QUEUED`` / ``FAILED_RETRYABLE`` job ids (dependency satisfied, attempts left).

    Used by periodic Celery dispatch so work re-queued after worker loss (or never dispatched)
    still reaches ``tasks.run_job`` without relying solely on ingest seeding.

    Optional ``namespace`` / ``project_key`` narrow the candidate set (same semantics as
    :func:`dispatch_scope_from_env`).
    """
    cap = max(1, min(5000, int(limit)))
    runnable_qm = _status_placeholders(_RUNNABLE_JOB_STATUSES)
    dep = _sql_dependency_satisfied()
    scope_frag, scope_args = _jobs_scope_sql_fragment(namespace, project_key, table_alias="jobs")
    now = int(time.time())
    rows = conn.execute(
        f"""
        SELECT id FROM jobs
        WHERE status IN ({runnable_qm})
          AND attempt < max_attempts
          AND (
            status != 'FAILED_RETRYABLE'
            OR COALESCE(updated_at, 0) <= ? - (
              CASE
                WHEN attempt <= 1 THEN 5
                WHEN attempt = 2 THEN 15
                WHEN attempt = 3 THEN 45
                ELSE 300
              END + (id % 7)
            )
          )
          AND {dep}
          {scope_frag}
        ORDER BY priority DESC, enqueued_at ASC, id ASC
        LIMIT ?
        """,
        (*_RUNNABLE_JOB_STATUSES, now, *scope_args, cap),
    ).fetchall()
    return [int(r[0]) for r in rows]


def get_job(conn: sqlite3.Connection, *, job_id: int) -> dict[str, Any] | None:
    """Load one job by id."""
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return dict(row) if row is not None else None


def list_job_ids_by_trace_id(conn: sqlite3.Connection, *, trace_id: str) -> list[int]:
    """Return job ids with this ``trace_id`` (oldest / lowest id first)."""
    tid = (trace_id or "").strip()
    if not tid:
        return []
    rows = conn.execute(
        "SELECT id FROM jobs WHERE trace_id = ? ORDER BY id ASC",
        (tid,),
    ).fetchall()
    return [int(r[0]) for r in rows]


def get_jobs_dispatch_metadata(
    conn: sqlite3.Connection,
    job_ids: list[int],
) -> list[dict[str, Any]]:
    """
    Minimal columns for dispatch policy: ``id``, ``job_type``, ``priority``, ``enqueued_at``,
    ``provider``, ``stage_name``, ``payload_json`` (for executor routing), ``namespace``,
    ``project_key`` (platform scope), plus ``required_executor_class`` (derived).

    Preserves the order of ``job_ids`` in the result (skips missing ids).
    """
    from utils.worker_pools import required_executor_class_for_job

    if not job_ids:
        return []
    qm = ",".join("?" * len(job_ids))
    rows = conn.execute(
        f"""
        SELECT id, job_type, priority, enqueued_at, provider, stage_name, payload_json,
               namespace, project_key
        FROM jobs
        WHERE id IN ({qm})
        """,
        job_ids,
    ).fetchall()
    by_id = {int(r["id"]): dict(r) for r in rows}
    out: list[dict[str, Any]] = []
    for jid in job_ids:
        r = by_id.get(int(jid))
        if r is not None:
            d = dict(r)
            d["required_executor_class"] = required_executor_class_for_job(d)
            out.append(d)
    return out


def list_jobs(
    conn: sqlite3.Connection,
    *,
    statuses: list[str] | None = None,
    job_type: str | None = None,
    worker_id: int | None = None,
    session_id: int | None = None,
    photo_id: int | None = None,
    root_job_id: int | None = None,
    trace_id: str | None = None,
    limit: int = 100,
    offset: int = 0,
    sort: str = "created_at",
    namespace: str | None = None,
    project_key: str | None = None,
) -> list[dict[str, Any]]:
    """List jobs with optional filters.

    ``sort``: ``created_at`` (default, descending) or ``updated_at`` (descending).
    If ``namespace`` and/or ``project_key`` are set, filter to that scope (use ``'default'`` to match
    only legacy / unset semantic bucket).
    """
    clauses: list[str] = []
    args: list[Any] = []
    if statuses:
        qm = ",".join("?" * len(statuses))
        clauses.append(f"status IN ({qm})")
        args.extend(statuses)
    if job_type is not None:
        clauses.append("job_type = ?")
        args.append(job_type)
    if namespace is not None:
        clauses.append("namespace = ?")
        args.append(_coalesce_job_scope(namespace, default=_DEFAULT_JOB_NAMESPACE))
    if project_key is not None:
        clauses.append("project_key = ?")
        args.append(_coalesce_job_scope(project_key, default=_DEFAULT_PROJECT_KEY))
    if worker_id is not None:
        clauses.append("worker_id = ?")
        args.append(worker_id)
    if session_id is not None:
        clauses.append("session_id = ?")
        args.append(session_id)
    if photo_id is not None:
        clauses.append("photo_id = ?")
        args.append(photo_id)
    if root_job_id is not None:
        clauses.append("root_job_id = ?")
        args.append(root_job_id)
    if trace_id is not None and str(trace_id).strip():
        clauses.append("trace_id LIKE ?")
        args.append(f"%{str(trace_id).strip()}%")
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    order_col = "updated_at" if sort == "updated_at" else "created_at"
    args.extend([max(1, limit), max(0, offset)])
    rows = conn.execute(
        f"""
        SELECT *
        FROM jobs
        {where_sql}
        ORDER BY {order_col} DESC, id DESC
        LIMIT ? OFFSET ?
        """,
        args,
    ).fetchall()
    return [dict(r) for r in rows]


def list_jobs_for_stage_group(
    conn: sqlite3.Connection,
    *,
    root_job_id: int,
) -> list[dict[str, Any]]:
    """All rows in a stage group: ``root_job_id`` matches, or the root row id itself. Sorted by ``stage_order``."""
    r = int(root_job_id)
    rows = conn.execute(
        """
        SELECT * FROM jobs
        WHERE id = ? OR root_job_id = ?
        ORDER BY COALESCE(stage_order, 0) ASC, id ASC
        """,
        (r, r),
    ).fetchall()
    return [dict(x) for x in rows]
