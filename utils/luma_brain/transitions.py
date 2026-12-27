"""Claim jobs and move them through their lifecycle, fenced by claim generation."""
from __future__ import annotations

import sqlite3
import time
from typing import Any

from utils.luma_brain.artifacts import sync_job_artifacts_from_success_event
from utils.luma_brain.jobs import append_job_event
from utils.luma_brain.states import (
    ClaimFenceError,
    JOB_STATUSES_ACTIVE_PIPELINE,
    _RUNNABLE_JOB_STATUSES,
    _sql_dependency_satisfied,
    _status_placeholders,
    job_transition_is_documented_ssot,
)
from utils.luma_brain.workers import worker_executor_claim_gate_for_job, worker_runtime_admission


def assert_active_claim(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    claim_generation: int,
    worker_id: int,
) -> None:
    """Reject side effects from a cancelled, requeued, or otherwise stale executor."""
    row = conn.execute(
        "SELECT status, claim_generation, worker_id FROM jobs WHERE id=?",
        (job_id,),
    ).fetchone()
    if row is None:
        raise ClaimFenceError(f"job {job_id}: claim row no longer exists")
    if (
        str(row["status"]) not in JOB_STATUSES_ACTIVE_PIPELINE
        or int(row["claim_generation"] or 0) != int(claim_generation)
        or row["worker_id"] is None
        or int(row["worker_id"]) != int(worker_id)
    ):
        raise ClaimFenceError(
            f"job {job_id}: side-effect fence rejected "
            f"status={row['status']!r} generation={row['claim_generation']!r} "
            f"worker_id={row['worker_id']!r}"
        )


def claim_jobs(
    conn: sqlite3.Connection,
    *,
    worker_id: int,
    job_type: str | None = None,
    limit: int = 1,
) -> list[dict[str, Any]]:
    """Atomically claim next runnable jobs in priority order."""
    if limit <= 0:
        return []
    now = int(time.time())
    conn.execute("BEGIN IMMEDIATE")
    try:
        runnable_qm = _status_placeholders(_RUNNABLE_JOB_STATUSES)
        dep = _sql_dependency_satisfied()
        where = f"""
            status IN ({runnable_qm})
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
        """
        args: list[Any] = [*_RUNNABLE_JOB_STATUSES, now]
        if job_type is not None:
            where += " AND job_type = ?"
            args.append(job_type)
        fetch_cap = min(500, max(limit * 100, limit))
        args.append(fetch_cap)
        rows = conn.execute(
            f"""
            SELECT id, status, enqueued_at, job_type, stage_name, payload_json
            FROM jobs
            WHERE {where}
            ORDER BY priority DESC, enqueued_at ASC, id ASC
            LIMIT ?
            """,
            args,
        ).fetchall()
        if not rows:
            conn.commit()
            return []

        claimed_job_ids: list[int] = []
        for row in rows:
            if len(claimed_job_ids) >= limit:
                break
            adm = worker_runtime_admission(conn, worker_id=worker_id)
            if not adm["ok"]:
                break
            job_id = int(row["id"])
            probe_d: dict[str, Any] = {
                "id": job_id,
                "job_type": row["job_type"],
                "stage_name": row["stage_name"],
                "payload_json": row["payload_json"],
            }
            gate = worker_executor_claim_gate_for_job(conn, worker_id=worker_id, job_row=probe_d)
            if not gate["ok"]:
                continue
            prev_status = str(row["status"])
            enqueued_at = int(row["enqueued_at"] or now)
            queue_wait_ms = max(0, (now - enqueued_at) * 1000)
            updated = conn.execute(
                f"""
                UPDATE jobs
                SET status = 'CLAIMED',
                    worker_id = ?,
                    attempt = attempt + 1,
                    claim_generation = COALESCE(claim_generation, 0) + 1,
                    claimed_at = ?,
                    queue_wait_ms = ?,
                    updated_at = ?
                WHERE id = ? AND status IN ({runnable_qm}) AND attempt < max_attempts
                """,
                (worker_id, now, queue_wait_ms, now, job_id, *_RUNNABLE_JOB_STATUSES),
            ).rowcount
            if updated <= 0:
                continue
            append_job_event(
                conn,
                job_id=job_id,
                from_status=prev_status,
                to_status="CLAIMED",
                message="job claimed",
                payload={"worker_id": worker_id, "queue_wait_ms": queue_wait_ms},
            )
            claimed_job_ids.append(job_id)
        if not claimed_job_ids:
            conn.commit()
            return []
        qm = ",".join("?" * len(claimed_job_ids))
        claimed_rows = conn.execute(
            f"SELECT * FROM jobs WHERE id IN ({qm}) ORDER BY priority DESC, enqueued_at ASC, id ASC",
            claimed_job_ids,
        ).fetchall()
        conn.commit()
        return [dict(r) for r in claimed_rows]
    except Exception:
        conn.rollback()
        raise


def update_job_status(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    to_status: str,
    message: str | None = None,
    payload: dict[str, Any] | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    preprocess_ms: int | None = None,
    inference_ms: int | None = None,
    postprocess_ms: int | None = None,
    total_latency_ms: int | None = None,
    fence_claim_generation: int | None = None,
    fence_worker_id: int | None = None,
    enforce_documented_transition: bool = False,
) -> None:
    """
    Update ``jobs.status`` (+ optional metrics / error columns) and append ``job_events``.

    **Transition policy:** this function intentionally does **not** reject “unexpected” ``from_status → to_status``
    pairs — operators, migrations, and future code paths may need flexibility. For the documented machine,
    see :data:`DOCUMENTED_PIPELINE_FORWARD_EDGES`, :data:`DOCUMENTED_MAINTENANCE_EDGES`, and
    :func:`job_transition_is_documented_ssot`.

    Note: ``started_at`` is seeded when entering ``PREPROCESSING|INFERENCING|POSTPROCESSING`` from
    ``QUEUED`` or ``CLAIMED``; production executors should **claim** before pipeline stages, but the SQL
    allows ``QUEUED → PREPROCESSING`` if a caller bypasses claim.

    When ``fence_claim_generation`` is set, the write is rejected with :class:`ClaimFenceError` unless the
    row is still an active pipeline status owned by that generation (and optional ``fence_worker_id``).
    """
    now = int(time.time())
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT status, claim_generation, worker_id FROM jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"job id not found: {job_id}")
        from_status = str(row["status"])
        if enforce_documented_transition and not job_transition_is_documented_ssot(
            from_status, to_status
        ):
            raise ValueError(
                f"job {job_id}: undocumented transition {from_status!r} -> {to_status!r}"
            )
        if fence_claim_generation is not None:
            cur_gen = int(row["claim_generation"] or 0)
            if cur_gen != int(fence_claim_generation):
                raise ClaimFenceError(
                    f"job {job_id}: stale claim_generation "
                    f"(have={cur_gen}, fence={fence_claim_generation})"
                )
            if fence_worker_id is not None:
                cur_wid = row["worker_id"]
                if cur_wid is None or int(cur_wid) != int(fence_worker_id):
                    raise ClaimFenceError(
                        f"job {job_id}: stale worker_id fence "
                        f"(have={cur_wid}, fence={fence_worker_id})"
                    )
            if from_status not in JOB_STATUSES_ACTIVE_PIPELINE:
                raise ClaimFenceError(
                    f"job {job_id}: fenced write while status={from_status!r} (not active)"
                )

        sets = ["status = ?", "updated_at = ?"]
        vals: list[Any] = [to_status, now]
        if to_status == "CANCELLED":
            sets.extend(
                [
                    "claim_generation = COALESCE(claim_generation, 0) + 1",
                    "worker_id = NULL",
                    "claimed_at = NULL",
                ]
            )
        if to_status in ("PREPROCESSING", "INFERENCING", "POSTPROCESSING") and from_status in ("QUEUED", "CLAIMED"):
            sets.append("started_at = COALESCE(started_at, ?)")
            vals.append(now)
        if to_status in ("SUCCEEDED", "FAILED_RETRYABLE", "FAILED_PERMANENT", "CANCELLED", "DEAD_LETTERED"):
            sets.append("finished_at = ?")
            vals.append(now)
        if error_code is not None:
            sets.append("error_code = ?")
            vals.append(error_code)
        if error_message is not None:
            sets.append("error_message = ?")
            vals.append(error_message)
        if preprocess_ms is not None:
            sets.append("preprocess_ms = ?")
            vals.append(preprocess_ms)
        if inference_ms is not None:
            sets.append("inference_ms = ?")
            vals.append(inference_ms)
        if postprocess_ms is not None:
            sets.append("postprocess_ms = ?")
            vals.append(postprocess_ms)
        if total_latency_ms is not None:
            sets.append("total_latency_ms = ?")
            vals.append(total_latency_ms)
        vals.append(job_id)
        conn.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id = ?", vals)
        ev_id = append_job_event(
            conn,
            job_id=job_id,
            from_status=from_status,
            to_status=to_status,
            message=message,
            payload=payload,
        )
        if to_status == "SUCCEEDED":
            sync_job_artifacts_from_success_event(
                conn, job_id=job_id, job_event_id=ev_id, payload=payload
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def fail_job_retryable(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    error_code: str | None = None,
    error_message: str | None = None,
    payload: dict[str, Any] | None = None,
    fence_claim_generation: int | None = None,
    fence_worker_id: int | None = None,
) -> str:
    """
    After a failing **execution**, move the row to ``FAILED_RETRYABLE`` so dispatch can reclaim it,
    unless the **claim budget** is exhausted — then ``DEAD_LETTERED``.

    Preconditions (caller contract): invoked while the row reflects an in-flight worker attempt that
    is ending in error (typically statuses in ``JOB_STATUSES_ACTIVE_PIPELINE``).

    Exhaustion rule (consistent with LIST/claim SQL filtering ``attempt < max_attempts``):

    - ``attempt`` counts successful claims (``JobLifecycle.claim`` / :func:`claim_jobs` increments it once per claim).
    - When ``fail_job_retryable`` runs immediately after attempt *N*, if ``N >= max_attempts`` **and**
      ``max_attempts > 0``, the SSOT transitions to ``DEAD_LETTERED`` (no further automatic claims).

    Misconfiguration guard: ``max_attempts <= 0`` cannot satisfy any claim predicate; callers should
    not create such rows, but when seen we dead-letter rather than looping ``FAILED_RETRYABLE`` forever.
    (:func:`reconcile_exhausted_retryable_to_dead_letter` still handles legacy stuck ``FAILED_RETRYABLE``.)

    Returns the status written: ``FAILED_RETRYABLE`` or ``DEAD_LETTERED``.
    """
    row = conn.execute(
        "SELECT attempt, max_attempts FROM jobs WHERE id = ?",
        (job_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"job id not found: {job_id}")
    attempt = int(row["attempt"] or 0)
    max_attempts = int(row["max_attempts"] or 0)
    exhausted = False
    merge_extra: dict[str, Any]
    if max_attempts <= 0:
        exhausted = True
        merge_extra = {"reason": "invalid_max_attempts_non_positive", "attempt": attempt, "max_attempts": max_attempts}
    elif max_attempts > 0 and attempt >= max_attempts:
        exhausted = True
        merge_extra = {"reason": "max_attempts_exhausted", "attempt": attempt, "max_attempts": max_attempts}
    if exhausted:
        merged = dict(payload or {})
        merged.update(merge_extra)
        dl_message = (
            "job dead-lettered (invalid max_attempts configuration)"
            if max_attempts <= 0
            else "job dead-lettered (max attempts exhausted)"
        )
        fail_job_dead_lettered(
            conn,
            job_id=job_id,
            error_code=error_code,
            error_message=error_message,
            payload=merged,
            message=dl_message,
            fence_claim_generation=fence_claim_generation,
            fence_worker_id=fence_worker_id,
        )
        return "DEAD_LETTERED"
    update_job_status(
        conn,
        job_id=job_id,
        to_status="FAILED_RETRYABLE",
        message="job failed (retryable)",
        payload=payload,
        error_code=error_code,
        error_message=error_message,
        fence_claim_generation=fence_claim_generation,
        fence_worker_id=fence_worker_id,
    )
    return "FAILED_RETRYABLE"


def fail_job_dead_lettered(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    error_code: str | None = None,
    error_message: str | None = None,
    payload: dict[str, Any] | None = None,
    message: str | None = None,
    fence_claim_generation: int | None = None,
    fence_worker_id: int | None = None,
) -> None:
    """Terminal state: no automatic retries; requires human retry or new job."""
    update_job_status(
        conn,
        job_id=job_id,
        to_status="DEAD_LETTERED",
        message=message or "job dead-lettered (max attempts exhausted)",
        payload=payload,
        error_code=error_code,
        error_message=error_message,
        fence_claim_generation=fence_claim_generation,
        fence_worker_id=fence_worker_id,
    )


def fail_job_permanent(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    error_code: str | None = None,
    error_message: str | None = None,
    payload: dict[str, Any] | None = None,
    fence_claim_generation: int | None = None,
    fence_worker_id: int | None = None,
) -> None:
    """Mark job failed permanently."""
    update_job_status(
        conn,
        job_id=job_id,
        to_status="FAILED_PERMANENT",
        message="job failed (permanent)",
        payload=payload,
        error_code=error_code,
        error_message=error_message,
        fence_claim_generation=fence_claim_generation,
        fence_worker_id=fence_worker_id,
    )


def mark_job_succeeded(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    preprocess_ms: int | None = None,
    inference_ms: int | None = None,
    postprocess_ms: int | None = None,
    total_latency_ms: int | None = None,
    payload: dict[str, Any] | None = None,
    fence_claim_generation: int | None = None,
    fence_worker_id: int | None = None,
) -> None:
    """Mark job succeeded with optional latency metrics."""
    update_job_status(
        conn,
        job_id=job_id,
        to_status="SUCCEEDED",
        message="job succeeded",
        payload=payload,
        preprocess_ms=preprocess_ms,
        inference_ms=inference_ms,
        postprocess_ms=postprocess_ms,
        total_latency_ms=total_latency_ms,
        fence_claim_generation=fence_claim_generation,
        fence_worker_id=fence_worker_id,
    )
