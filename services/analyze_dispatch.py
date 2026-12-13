"""Single path for creating ANALYZE_* jobs and dispatching ``tasks.run_job``.

Used by gallery ``/api/tasks/analyze`` and studio ``/api/studio/analyze(-bulk)`` so dedupe,
job-type choice and payload options cannot drift between the two entry points.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from utils.logging_context import new_trace_id
from utils.luma_brain import (
    analyze_path_job_payload,
    brain_connect,
    create_analyze_path_job,
    create_job,
    get_job,
)
from utils.studio_sessions import find_brain_session_id, find_runnable_analyze_job_id


def enqueue_analyze(
    *,
    previews_dir: str,
    send_task: Callable[..., Any],
    config_path: str = "configs/livehouse.yaml",
    enable_checkpoint: bool = True,
    force_full_rerun: bool = False,
    max_workers: int | None = None,
    score_all_images: bool = False,
    analysis_mode: str = "livehouse",
    trace_prefix: str = "analyze",
) -> dict[str, Any]:
    """Reuse a runnable job for ``previews_dir`` or create one, then dispatch ``tasks.run_job``.

    Job type: ``ANALYZE_SESSION`` when the folder is a known brain session (so the executor
    finalizes the session outcome), otherwise ``ANALYZE_PATH``. Both carry the same canonical
    payload from :func:`utils.luma_brain.analyze_path_job_payload`.

    Returns ``status="already_running"`` (with ``job_trace_id``) or ``status="QUEUED"`` (with
    ``run_task_id``). DB / broker errors propagate to the caller.
    """
    trace_id = new_trace_id(trace_prefix)
    payload = analyze_path_job_payload(
        source_dir=previews_dir,
        config_path=config_path,
        max_workers=max_workers,
        enable_checkpoint=enable_checkpoint,
        force_full_rerun=force_full_rerun,
        score_all_images=score_all_images,
        analysis_mode=analysis_mode,
    )

    conn = brain_connect()
    try:
        sid = find_brain_session_id(conn, previews_dir)
        existing_id = find_runnable_analyze_job_id(
            conn,
            previews_dir=previews_dir,
            brain_session_id=sid,
        )
        if existing_id is not None:
            existing = get_job(conn, job_id=existing_id) or {}
            return {
                "status": "already_running",
                "job_id": existing_id,
                "job_trace_id": str(existing.get("trace_id") or ""),
                "request_trace_id": trace_id,
            }
        if sid is not None:
            job_type = "ANALYZE_SESSION"
            job_id = create_job(
                conn,
                job_type=job_type,
                session_id=sid,
                trace_id=trace_id,
                payload=payload,
            )
        else:
            job_type = "ANALYZE_PATH"
            job_id = create_analyze_path_job(
                conn,
                source_dir=previews_dir,
                config_path=config_path,
                max_workers=payload["max_workers"],
                enable_checkpoint=payload["enable_checkpoint"],
                force_full_rerun=payload["force_full_rerun"],
                score_all_images=payload["score_all_images"],
                analysis_mode=payload["analysis_mode"],
                trace_id=trace_id,
            )
    finally:
        conn.close()

    task = send_task("tasks.run_job", args=[job_id])
    return {
        "status": "QUEUED",
        "job_id": job_id,
        "job_type": job_type,
        "trace_id": trace_id,
        "run_task_id": task.id,
    }
