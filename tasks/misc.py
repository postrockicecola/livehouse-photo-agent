"""Additional optional Celery tasks (professional workflow hook, staged session pipeline).

**Not the primary pipeline package:** execution SSOT lives in ``tasks/run_job.py`` + ``tasks/ingest.py``.
"""
from __future__ import annotations

from typing import Any, Dict

from celery.utils.log import get_task_logger

from celery_app import celery_app
from utils.logging_context import new_trace_id

logger = get_task_logger(__name__)


def _load_luma_callable():
    """Resolve optional ``luma_professional_workflow`` entrypoint if present in the repo."""
    try:
        from luma_professional_workflow import luma_professional_workflow  # type: ignore

        return luma_professional_workflow, "luma_professional_workflow.luma_professional_workflow"
    except Exception:
        return None, None


@celery_app.task(name="tasks.run_luma_professional_workflow", bind=True)
def run_luma_professional_workflow(self, raw_path: str, out_path: str) -> Dict[str, Any]:
    """
    Execute luma professional workflow as async Celery task.
    """
    fn, source_name = _load_luma_callable()
    if fn is None:
        raise RuntimeError(
            "No luma workflow callable found. Add `luma_professional_workflow.py` "
            "with `luma_professional_workflow(raw_path, out_path)` "
            "(legacy `luma_render2` fallback was removed)."
        )

    logger.info("Running luma workflow via %s", source_name)
    fn(raw_path, out_path)
    return {
        "ok": True,
        "workflow": source_name,
        "raw_path": raw_path,
        "out_path": out_path,
    }


@celery_app.task(name="tasks.start_staged_session_pipeline", bind=True)
def start_staged_session_pipeline(
    self,
    session_id: int,
    config_path: str = "configs/livehouse.yaml",
) -> Dict[str, Any]:
    """
    Opt-in: create linear ``PIPELINE_STAGE`` jobs for a session and dispatch the first stage.
    Does **not** run the monolithic ``AestheticPipeline``; use ``seed_analyze_session_jobs`` for that.
    """
    from utils.luma_brain import brain_connect, create_linear_staged_session_jobs

    trace_id = new_trace_id("staged_pipeline")
    conn = brain_connect()
    try:
        out = create_linear_staged_session_jobs(
            conn,
            session_id=int(session_id),
            trace_id=trace_id,
            config_path=config_path,
        )
    finally:
        conn.close()
    first = (out.get("stage_job_ids") or [None])[0]
    if first is not None:
        celery_app.send_task("tasks.run_job", args=[int(first)])
    return {**out, "trace_id": trace_id, "dispatched_job_id": first}
