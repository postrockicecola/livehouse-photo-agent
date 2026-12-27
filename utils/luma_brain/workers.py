"""Worker registry, heartbeats, admission and dispatch headroom."""
from __future__ import annotations

import os
import sqlite3
import time
from typing import Any

from utils.luma_brain.states import (
    WORKER_STATUS_CONTROL_BLOCK_HEARTBEAT,
    _ACTIVE_JOB_STATUSES,
    _status_placeholders,
)


def count_active_jobs_for_worker(conn: sqlite3.Connection, worker_id: int) -> int:
    """Pipeline execution slots currently owned by ``worker_id`` (see ``_ACTIVE_JOB_STATUSES``)."""
    qm = _status_placeholders(_ACTIVE_JOB_STATUSES)
    row = conn.execute(
        f"SELECT COUNT(*) AS c FROM jobs WHERE worker_id = ? AND status IN ({qm})",
        (int(worker_id), *_ACTIVE_JOB_STATUSES),
    ).fetchone()
    return int(row["c"]) if row is not None else 0


def executor_pool_headroom_for_dispatch(conn: sqlite3.Connection) -> dict[str, Any]:
    """
    Remaining slots per ``required_executor_class`` for ONLINE workers.

    wildcard/Omnivore pools (``general``, legacy ``celery`` / ``generic``) contribute to **every**
    routing bucket so single-worker Celery setups stay compatible.

    ``inflight`` is derived from **live** ``jobs`` rows (``COUNT`` in active pipeline statuses),
    not the ``workers.inflight`` mirror column — so Celery concurrency > 1 matches admission.
    """
    from utils.worker_pools import JOB_ROUTING_EXECUTOR_CLASSES, split_legacy_and_specific_capacity

    qm = _status_placeholders(_ACTIVE_JOB_STATUSES)
    rows = conn.execute(
        f"""
        SELECT w.id AS worker_id, w.worker_type, w.capacity,
               (
                 SELECT COUNT(*) FROM jobs j
                 WHERE j.worker_id = w.id AND j.status IN ({qm})
               ) AS live_inflight
        FROM workers w
        WHERE w.status = 'ONLINE'
        """,
        _ACTIVE_JOB_STATUSES,
    ).fetchall()
    wildcard = 0
    specific = {p: 0 for p in JOB_ROUTING_EXECUTOR_CLASSES}
    for r in rows:
        free, tag = split_legacy_and_specific_capacity(
            worker_type_raw=r["worker_type"],
            capacity=r["capacity"],
            inflight=r["live_inflight"],
        )
        if tag is None:
            wildcard += free
        elif tag in specific:
            specific[tag] += free
        else:
            from utils.worker_pools import EXECUTOR_INFERENCE

            specific[EXECUTOR_INFERENCE] += free
    effective = {p: wildcard + specific[p] for p in JOB_ROUTING_EXECUTOR_CLASSES}
    return {
        "wildcard_headroom": wildcard,
        "specific_only_headroom": specific,
        "effective_headroom_by_required_pool": effective,
    }


def cluster_headroom_for_dispatch(
    conn: sqlite3.Connection,
) -> dict[str, Any]:
    """
    Sum ``capacity - live_inflight`` for ``ONLINE`` workers (AI-infra style dispatch signal).

    Used by the scheduler to avoid blasting more Celery ``run_job`` tasks than the
    pool can plausibly execute; jobs remain ``QUEUED`` in SSOT when not dispatched.

    Live inflight counts **pipeline-active** rows on ``jobs`` for each ONLINE worker —
    aligns with admission even when Celery concurrency > 1. The ``workers.inflight``
    column is a best-effort mirror for dashboards only.

    ``total_worker_rows`` counts all ``workers`` rows. When this is >0 but
    ``total_capacity`` is 0 (e.g. every worker is ``PAUSED``/``DRAINING``), schedulers
    should treat **admission** as fully saturated (``headroom`` 0) so dispatch stops.

    **Control-plane states:** only ``status = ONLINE`` contributes ``capacity`` here.
    ``DRAINING`` / ``PAUSED`` / ``ERROR`` / ``OFFLINE`` rows are omitted from totals (no new Celery work),
    consistent with ``worker_runtime_admission``.

    ``executor_pools`` breaks headroom down by logical executor class so dispatch can skip jobs whose
    pool has no ONLINE capacity (see ``utils.worker_pools``).
    """
    qm = _status_placeholders(_ACTIVE_JOB_STATUSES)
    row = conn.execute(
        f"""
        SELECT
          (SELECT COUNT(*) FROM workers) AS total_worker_rows,
          (SELECT COALESCE(SUM(CASE WHEN status = 'ONLINE' THEN 1 ELSE 0 END), 0) FROM workers) AS online_workers,
          (SELECT COALESCE(SUM(CASE WHEN status = 'ONLINE' THEN capacity ELSE 0 END), 0) FROM workers) AS total_capacity,
          (
            SELECT COALESCE(SUM(live), 0) FROM (
              SELECT (
                SELECT COUNT(*) FROM jobs j
                WHERE j.worker_id = w.id AND j.status IN ({qm})
              ) AS live
              FROM workers w
              WHERE w.status = 'ONLINE'
            )
          ) AS total_inflight
        """,
        _ACTIVE_JOB_STATUSES,
    ).fetchone()
    if row is None:
        return {
            "total_worker_rows": 0,
            "online_workers": 0,
            "total_capacity": 0,
            "total_inflight": 0,
            "headroom": 0,
            "executor_pools": executor_pool_headroom_for_dispatch(conn),
        }
    cap = int(row["total_capacity"] or 0)
    inf = int(row["total_inflight"] or 0)
    headroom = max(0, cap - inf)
    nrows = int(row["total_worker_rows"] or 0)
    return {
        "total_worker_rows": nrows,
        "online_workers": int(row["online_workers"] or 0),
        "total_capacity": cap,
        "total_inflight": inf,
        "headroom": headroom,
        "executor_pools": executor_pool_headroom_for_dispatch(conn),
    }


def worker_runtime_admission(
    conn: sqlite3.Connection,
    *,
    worker_id: int,
) -> dict[str, Any]:
    """
    Whether this worker may **claim a new** job: ``ONLINE`` and live inflight < capacity.

    Live inflight = count of ``jobs`` rows in ``CLAIMED|PREPROCESSING|INFERENCING|POSTPROCESSING``
    with ``worker_id`` set — matches Celery prefork running multiple ``run_job`` tasks on one SSOT row.

    **Status semantics (scheduling):**
        - ``ONLINE`` — eligible for claims and counts toward dispatch headroom (subject to capacity).
        - ``DRAINING`` — finish in-flight work only; denies new claims; excluded from ONLINE headroom
          so orchestration does not assign fresh ``run_job`` via cluster capacity.
        - ``PAUSED`` — operator halt; denies new claims; excluded from ONLINE headroom; heartbeats from
          the worker binary do not downgrade this state (:func:`heartbeat_worker`).
        - ``ERROR`` — broken / quarantined; denies new claims; excluded from ONLINE headroom; typically
          set by failed tasks or operators until ``resume``.
        - ``OFFLINE`` — not accepting work; denies new claims; excluded from ONLINE headroom.

    ``workers.inflight`` is updated opportunistically for telemetry; admission never trusts it alone.
    """
    row = conn.execute(
        "SELECT id, status, capacity FROM workers WHERE id = ?",
        (int(worker_id),),
    ).fetchone()
    live = count_active_jobs_for_worker(conn, int(worker_id))
    if row is None:
        return {
            "ok": False,
            "reason": "worker_not_found",
            "message": "worker id not in workers table",
        }
    st = str(row["status"] or "")
    cap = int(row["capacity"] or 0)
    inf = live
    if st != "ONLINE":
        return {
            "ok": False,
            "reason": "worker_status",
            "message": f"status {st!r} does not accept new work (need ONLINE)",
            "status": st,
            "capacity": cap,
            "inflight": inf,
        }
    if cap <= 0:
        return {
            "ok": False,
            "reason": "zero_capacity",
            "message": "capacity must be > 0 to claim",
            "status": st,
            "capacity": cap,
            "inflight": inf,
        }
    if inf >= cap:
        return {
            "ok": False,
            "reason": "at_capacity",
            "message": "live_inflight >= capacity",
            "status": st,
            "capacity": cap,
            "inflight": inf,
        }
    return {
        "ok": True,
        "reason": None,
        "message": None,
        "status": st,
        "capacity": cap,
        "inflight": inf,
    }


def worker_executor_claim_gate_for_job(
    conn: sqlite3.Connection,
    *,
    worker_id: int,
    job_row: dict[str, Any],
) -> dict[str, Any]:
    """
    Whether the worker row's executor pool may claim ``job_row`` (after runtime admission).

    See ``utils.worker_pools`` for routing rules and legacy omnivore pools.
    """
    from utils.worker_pools import required_executor_class_for_job, worker_pool_accepts_job

    required = required_executor_class_for_job(job_row)
    wrow = conn.execute(
        "SELECT worker_type FROM workers WHERE id = ?",
        (int(worker_id),),
    ).fetchone()
    if wrow is None:
        return {
            "ok": False,
            "reason": "worker_not_found",
            "required_executor_class": required,
            "worker_executor_pool": None,
        }
    wt = str(wrow["worker_type"] or "")
    if not worker_pool_accepts_job(wt, required):
        return {
            "ok": False,
            "reason": "executor_pool_mismatch",
            "required_executor_class": required,
            "worker_executor_pool": wt,
        }
    return {
        "ok": True,
        "reason": None,
        "required_executor_class": required,
        "worker_executor_pool": wt,
    }


def set_worker_control_status(
    conn: sqlite3.Connection,
    *,
    worker_id: int,
    to_status: str,
) -> dict[str, Any]:
    """
    Operator/runtime control: set ``workers.status`` (``ONLINE|OFFLINE|PAUSED|DRAINING|ERROR``).

    Used by the infra API (pause / resume / drain / error). Emits no separate event table; SSOT
    is the row + ``last_heartbeat`` for ops tooling.
    """
    allowed = ("ONLINE", "OFFLINE", "PAUSED", "DRAINING", "ERROR")
    if to_status not in allowed:
        return {
            "ok": False,
            "worker_id": int(worker_id),
            "status": None,
            "message": f"invalid status (allowed: {allowed})",
        }
    now = int(time.time())
    conn.execute("BEGIN IMMEDIATE")
    try:
        cur = conn.execute("SELECT id, status FROM workers WHERE id = ?", (int(worker_id),)).fetchone()
        if cur is None:
            conn.rollback()
            return {
                "ok": False,
                "worker_id": int(worker_id),
                "status": None,
                "message": "worker not found",
            }
        from_status = str(cur["status"] or "")
        conn.execute(
            """
            UPDATE workers
            SET status = ?, updated_at = ?
            WHERE id = ?
            """,
            (to_status, now, int(worker_id)),
        )
        conn.commit()
        return {
            "ok": True,
            "worker_id": int(worker_id),
            "status": to_status,
            "message": None,
            "from_status": from_status,
        }
    except Exception:
        conn.rollback()
        raise


def register_or_update_worker(
    conn: sqlite3.Connection,
    *,
    worker_name: str,
    worker_type: str = "generic",
    status: str = "ONLINE",
    capacity: int = 1,
) -> int:
    """Create worker row if missing; otherwise refresh mutable attributes."""
    now = int(time.time())
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT id FROM workers WHERE worker_name = ?", (worker_name,)).fetchone()
        if row is None:
            cur = conn.execute(
                """
                INSERT INTO workers (
                    worker_name, worker_type, status, last_heartbeat, capacity, inflight, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (worker_name, worker_type, status, now, max(1, capacity), now, now),
            )
            worker_id = int(cur.lastrowid)
        else:
            worker_id = int(row["id"])
            current = conn.execute(
                "SELECT status FROM workers WHERE id = ?",
                (worker_id,),
            ).fetchone()
            cur_status = str(current["status"]) if current and current["status"] is not None else status
            # Do not let a reconnecting worker process overwrite operator pause/drain/error (control plane).
            effective = status
            if cur_status in WORKER_STATUS_CONTROL_BLOCK_HEARTBEAT:
                effective = cur_status
            conn.execute(
                """
                UPDATE workers
                SET worker_type = ?,
                    status = ?,
                    capacity = ?,
                    last_heartbeat = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (worker_type, effective, max(1, capacity), now, now, worker_id),
            )
        conn.commit()
        return worker_id
    except Exception:
        conn.rollback()
        raise


def heartbeat_worker(
    conn: sqlite3.Connection,
    *,
    worker_id: int,
    worker_name: str | None = None,
    worker_type: str | None = None,
    inflight: int | None = None,
    status: str | None = None,
) -> None:
    """Refresh worker heartbeat (+ optional worker identity/inflight/status)."""
    now = int(time.time())
    apply_status = status
    if status == "ONLINE":
        cur = conn.execute("SELECT status FROM workers WHERE id = ?", (int(worker_id),)).fetchone()
        if cur is not None and str(cur["status"] or "") in WORKER_STATUS_CONTROL_BLOCK_HEARTBEAT:
            apply_status = None
    sets = ["last_heartbeat = ?", "updated_at = ?"]
    vals: list[Any] = [now, now]
    if worker_name is not None:
        sets.append("worker_name = ?")
        vals.append(worker_name)
    if worker_type is not None:
        sets.append("worker_type = ?")
        vals.append(worker_type)
    if inflight is not None:
        sets.append("inflight = ?")
        vals.append(max(0, inflight))
    if apply_status is not None:
        sets.append("status = ?")
        vals.append(apply_status)
    vals.append(worker_id)
    conn.execute(f"UPDATE workers SET {', '.join(sets)} WHERE id = ?", vals)
    conn.commit()


def mark_stale_workers_offline(
    conn: sqlite3.Connection,
    *,
    stale_after_seconds: int | None = None,
) -> list[int]:
    """
    Mark ``ONLINE`` workers with stale heartbeats as ``OFFLINE``.

    Does not touch operator-controlled rows (``PAUSED`` / ``DRAINING`` / ``ERROR``).
    Returns affected worker ids.
    """
    if stale_after_seconds is None:
        raw = os.environ.get("LIVEHOUSE_WORKER_OFFLINE_AFTER_SECONDS", "180").strip()
        try:
            stale_after_seconds = max(60, int(raw))
        except ValueError:
            stale_after_seconds = 180
    if stale_after_seconds <= 0:
        return []
    now = int(time.time())
    cutoff = now - stale_after_seconds
    conn.execute("BEGIN IMMEDIATE")
    try:
        rows = conn.execute(
            """
            SELECT id FROM workers
            WHERE status = 'ONLINE'
              AND (last_heartbeat IS NULL OR last_heartbeat < ?)
            """,
            (cutoff,),
        ).fetchall()
        ids = [int(r["id"]) for r in rows]
        if ids:
            qm = ",".join("?" * len(ids))
            conn.execute(
                f"""
                UPDATE workers
                SET status = 'OFFLINE', updated_at = ?
                WHERE id IN ({qm})
                """,
                [now, *ids],
            )
        conn.commit()
        return ids
    except Exception:
        conn.rollback()
        raise
