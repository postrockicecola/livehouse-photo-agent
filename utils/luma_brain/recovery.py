"""Requeue, dead-letter and manually retry jobs whose execution was lost."""
from __future__ import annotations

import sqlite3
import time
from typing import Any

from utils.luma_brain.jobs import append_job_event
from utils.luma_brain.states import (
    JOB_STATUSES_MANUAL_RETRY_ALLOWED_FROM,
    _ACTIVE_JOB_STATUSES,
    _status_placeholders,
)
from utils.luma_brain.transitions import update_job_status


def _requeue_or_dead_letter_claimed_rows(
    conn: sqlite3.Connection,
    rows: list[Any],
    *,
    now: int,
    reason: str,
    base_payload: dict[str, Any],
) -> list[int]:
    """Release abandoned claims in ``rows`` (caller holds the write transaction).

    Rows with claim budget left go back to ``QUEUED``; exhausted ones become ``DEAD_LETTERED``.
    Both bump ``claim_generation`` (fencing zombie writers) and append a job event.
    Rows need ``id, status, worker_id, attempt, max_attempts, last_heartbeat``.
    """
    requeue_ids = [
        int(r["id"])
        for r in rows
        if int(r["max_attempts"] or 0) <= 0
        or int(r["attempt"] or 0) < int(r["max_attempts"] or 0)
    ]
    exhausted_ids = [int(r["id"]) for r in rows if int(r["id"]) not in requeue_ids]
    if requeue_ids:
        qm = ",".join("?" * len(requeue_ids))
        conn.execute(
            f"""
            UPDATE jobs
            SET status = 'QUEUED',
                worker_id = NULL,
                claimed_at = NULL,
                started_at = NULL,
                finished_at = NULL,
                claim_generation = COALESCE(claim_generation, 0) + 1,
                updated_at = ?
            WHERE id IN ({qm})
            """,
            (now, *requeue_ids),
        )
    if exhausted_ids:
        qm = ",".join("?" * len(exhausted_ids))
        conn.execute(
            f"""
            UPDATE jobs
            SET status = 'DEAD_LETTERED',
                worker_id = NULL,
                claimed_at = NULL,
                finished_at = ?,
                claim_generation = COALESCE(claim_generation, 0) + 1,
                updated_at = ?
            WHERE id IN ({qm})
            """,
            (now, now, *exhausted_ids),
        )
    for row in rows:
        payload: dict[str, Any] = dict(base_payload)
        if row["worker_id"] is not None:
            payload["worker_id"] = int(row["worker_id"])
        if row["last_heartbeat"] is not None:
            payload["worker_last_heartbeat"] = int(row["last_heartbeat"])
        exhausted = int(row["id"]) in exhausted_ids
        payload["attempt"] = int(row["attempt"] or 0)
        payload["max_attempts"] = int(row["max_attempts"] or 0)
        append_job_event(
            conn,
            job_id=int(row["id"]),
            from_status=str(row["status"]),
            to_status="DEAD_LETTERED" if exhausted else "QUEUED",
            message=(
                f"{reason}; dead-lettered because claim budget is exhausted"
                if exhausted
                else reason
            ),
            payload=payload,
        )
    return requeue_ids


def release_orphaned_claims_for_worker(
    conn: sqlite3.Connection,
    *,
    worker_id: int,
    claimed_before: int,
    reason: str = "orphaned claim released on worker boot",
    limit: int = 100,
) -> list[int]:
    """Release active claims a **previous process** left under the same ``worker_id``.

    Worker rows are keyed by a stable name (e.g. ``brain@general@dev``), so a restarted worker
    re-registers as the same id and keeps heartbeating. :func:`requeue_stuck_jobs` then never
    treats the old claims as stale and they pin capacity forever. Call this once at worker boot,
    with ``claimed_before`` = process start time, before this process claims anything.

    Returns ids moved back to ``QUEUED`` (exhausted claims are dead-lettered).
    """
    if limit <= 0:
        return []
    now = int(time.time())
    conn.execute("BEGIN IMMEDIATE")
    try:
        active_qm = _status_placeholders(_ACTIVE_JOB_STATUSES)
        rows = conn.execute(
            f"""
            SELECT j.id, j.status, j.worker_id, j.attempt, j.max_attempts,
                   w.last_heartbeat
            FROM jobs j
            LEFT JOIN workers w ON w.id = j.worker_id
            WHERE j.status IN ({active_qm})
              AND j.worker_id = ?
              AND j.claimed_at IS NOT NULL
              AND j.claimed_at < ?
            ORDER BY j.claimed_at ASC, j.id ASC
            LIMIT ?
            """,
            (*_ACTIVE_JOB_STATUSES, int(worker_id), int(claimed_before), limit),
        ).fetchall()
        if not rows:
            conn.commit()
            return []
        requeue_ids = _requeue_or_dead_letter_claimed_rows(
            conn,
            rows,
            now=now,
            reason=reason,
            base_payload={"released_on_worker_boot": True, "claimed_before": int(claimed_before)},
        )
        conn.commit()
        return requeue_ids
    except Exception:
        conn.rollback()
        raise


def requeue_stuck_jobs(
    conn: sqlite3.Connection,
    *,
    stale_after_seconds: int,
    worker_stale_after_seconds: int | None = None,
    limit: int = 100,
    reason: str = "stuck job requeued",
) -> list[int]:
    """
    Move stale active jobs back to QUEUED and clear worker claim.

    Claims that already consumed their ``max_attempts`` budget are moved to
    ``DEAD_LETTERED`` instead. Requeueing those rows would leave them permanently
    unclaimable because :func:`claim_jobs` requires ``attempt < max_attempts``.

    **Does not** increment ``attempt`` — this path recovers a **lost / abandoned claim**, not a failed
    execution retry (see module comment on ``attempt`` above).

    **Does** increment ``claim_generation`` so a zombie writer from the abandoned claim cannot
    terminate the row after requeue (see :class:`ClaimFenceError` / fenced ``mark_job_*``).

    Safety rule (minimal anti-false-positive):
    - Job must be in :data:`JOB_STATUSES_ACTIVE_PIPELINE`, with ``claimed_at`` older than
      ``stale_after_seconds``, **and**
    - Owning worker heartbeat must be stale past ``worker_stale_after_seconds`` (defaults to
      ``stale_after_seconds`` when omitted), **or** worker row missing / ``worker_id`` NULL.

    **Misclassification risk:** if heartbeats lag real liveness (long interval, network partition) or
    wall clocks skew, a still-running worker could be treated as dead — the row returns to ``QUEUED``
    while the old process might still finish. Fenced terminal writes reject that zombie; tune
    timeouts vs expected job duration and heartbeat frequency accordingly.
    """
    if stale_after_seconds <= 0 or limit <= 0:
        return []
    now = int(time.time())
    job_cutoff = now - stale_after_seconds
    worker_timeout = worker_stale_after_seconds if worker_stale_after_seconds is not None else stale_after_seconds
    if worker_timeout <= 0:
        return []
    worker_cutoff = now - worker_timeout
    conn.execute("BEGIN IMMEDIATE")
    try:
        active_qm = _status_placeholders(_ACTIVE_JOB_STATUSES)
        rows = conn.execute(
            f"""
            SELECT j.id, j.status, j.worker_id, j.attempt, j.max_attempts,
                   w.last_heartbeat
            FROM jobs j
            LEFT JOIN workers w ON w.id = j.worker_id
            WHERE j.status IN ({active_qm})
              AND j.claimed_at IS NOT NULL
              AND j.claimed_at <= ?
              AND (
                j.worker_id IS NULL
                OR w.id IS NULL
                OR w.last_heartbeat IS NULL
                OR w.last_heartbeat <= ?
              )
            ORDER BY j.claimed_at ASC, j.id ASC
            LIMIT ?
            """,
            (*_ACTIVE_JOB_STATUSES, job_cutoff, worker_cutoff, limit),
        ).fetchall()
        if not rows:
            conn.commit()
            return []
        requeue_ids = _requeue_or_dead_letter_claimed_rows(
            conn,
            rows,
            now=now,
            reason=reason,
            base_payload={
                "stale_after_seconds": stale_after_seconds,
                "worker_stale_after_seconds": worker_timeout,
            },
        )
        conn.commit()
        return requeue_ids
    except Exception:
        conn.rollback()
        raise


def reconcile_exhausted_retryable_to_dead_letter(
    conn: sqlite3.Connection,
    *,
    limit: int = 500,
) -> list[int]:
    """
    Promote ``FAILED_RETRYABLE`` rows whose **claim budget is already exhausted**
    (``attempt >= max_attempts`` with ``max_attempts > 0``) to ``DEAD_LETTERED``.

    These can appear when older code paths wrote ``FAILED_RETRYABLE`` without running the same
    exhaustion guard as :func:`fail_job_retryable`, or when ``max_attempts`` was lowered after failures.

    Each promotion uses :func:`update_job_status` (emits ``job_events``). Safe to run periodically
    alongside :func:`requeue_stuck_jobs`.
    """
    if limit <= 0:
        return []
    rows = conn.execute(
        """
        SELECT id
        FROM jobs
        WHERE status = 'FAILED_RETRYABLE'
          AND attempt >= max_attempts
          AND max_attempts > 0
        ORDER BY id ASC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    promoted: list[int] = []
    for r in rows:
        jid = int(r["id"])
        update_job_status(
            conn,
            job_id=jid,
            to_status="DEAD_LETTERED",
            message="dead-lettered: retries exhausted (reconciled)",
            payload={"source": "reconcile_exhausted_retryable_to_dead_letter"},
        )
        promoted.append(jid)
    return promoted


def manual_retry_job(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    source: str = "infra_api",
) -> dict[str, Any]:
    """
    Human-driven re-queue: ``QUEUED`` with a **fresh attempt budget** (``attempt`` reset to 0),
    worker claim cleared, and last error fields cleared. Emits a ``job_events`` row.

    Allowed from ``JOB_STATUSES_MANUAL_RETRY_ALLOWED_FROM`` (not from ``QUEUED`` or
    :data:`JOB_STATUSES_ACTIVE_PIPELINE`).
    """
    now = int(time.time())
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT id, status FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            conn.rollback()
            return {"ok": False, "job_id": job_id, "status": None, "message": "job not found"}
        cur = str(row["status"])
        if cur == "QUEUED" or cur in _ACTIVE_JOB_STATUSES:
            conn.rollback()
            return {
                "ok": True,
                "job_id": job_id,
                "status": cur,
                "message": "job already queued or active",
            }
        if cur not in JOB_STATUSES_MANUAL_RETRY_ALLOWED_FROM:
            conn.rollback()
            return {
                "ok": False,
                "job_id": job_id,
                "status": cur,
                "message": f"manual retry not supported from status {cur}",
            }
        conn.execute(
            """
            UPDATE jobs
            SET status = 'QUEUED',
                attempt = 0,
                worker_id = NULL,
                claimed_at = NULL,
                started_at = NULL,
                finished_at = NULL,
                error_code = NULL,
                error_message = NULL,
                updated_at = ?
            WHERE id = ?
            """,
            (now, job_id),
        )
        append_job_event(
            conn,
            job_id=job_id,
            from_status=cur,
            to_status="QUEUED",
            message="manual retry: reset attempts and re-queued",
            payload={"source": source, "attempt_reset": True},
        )
        conn.commit()
        return {
            "ok": True,
            "job_id": job_id,
            "status": "QUEUED",
            "message": "re-queued with attempt=0",
        }
    except Exception:
        conn.rollback()
        raise
