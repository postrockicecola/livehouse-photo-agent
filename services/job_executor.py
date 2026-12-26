"""
Orchestrates ``tasks.run_job``: worker handshake, claim, path resolution, pipeline, finalize.

**Recommended main path (execution core):** ``ingest → seed jobs → tasks.run_job(job_id) → *JobExecutor* →
:class:`~services.processor.pipeline_stage_runner.PipelineStageRunner` → inference →
artifacts (:mod:`services.job_artifacts`, ``analysis_results.json``, ``job_events``).

Celery is a stateless trigger; SSOT is ``jobs`` + ``job_events``. Do not add parallel executor
entrypoints without updating this contract.

**Compatibility / legacy (same runner, different entry):** ``AestheticPipeline.run``,
``run_pipeline.py``, Go mode A ``pipeline-cmd`` subprocess — bypass or weaken job visibility.

Photo ``ANALYZED`` updates (:func:`~services.processor.pipeline_stage_runner.finalize_session_if_needed`)
are ingest/outcome ledger only — not the execution state machine.
"""
from __future__ import annotations

import os
import time
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from celery.utils.log import get_task_logger

from infra.otel_bootstrap import set_current_span_attributes
from infra.worker_manager import WorkerManager, long_task_heartbeat
from services.gallery_film_prewarm import enqueue_gallery_cinestill_prewarm
from services.job_artifacts import (
    build_executor_success_base,
    build_success_artifact_event_payload,
)
from services.job_errors import classify_exception
from services.job_lifecycle import JobLifecycle
from services.job_payload import parse_job_payload
from services.processor.pipeline_stage_runner import (
    PipelineStageRunner,
    finalize_session_if_needed,
)
from utils.logging_context import make_log_extra, new_trace_id
from utils.luma_brain import (
    ClaimFenceError,
    brain_connect,
    count_active_jobs_for_worker,
    get_job,
)


@contextmanager
def _artifact_publish_lock(source_dir: str):
    """Serialize artifact publishers for one session across worker processes."""
    import fcntl

    lock_path = Path(source_dir) / ".luma_pipeline_staged" / "artifact-publish.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

logger = get_task_logger(__name__)


class JobExecutor:
    """Run one job by id using an optional Celery task instance for hostname context."""

    def __init__(self, task_self: Any | None = None) -> None:
        self._task_self = task_self

    def run(self, job_id: int) -> dict[str, Any]:
        conn = brain_connect()
        try:
            wm = WorkerManager.for_celery_task(conn, task_self=self._task_self)
            worker_id = wm.get_worker_id()
            wm.heartbeat(inflight=count_active_jobs_for_worker(conn, worker_id), status="ONLINE")

            lifecycle = JobLifecycle(conn)
            claimed, claim_err = lifecycle.claim(job_id, worker_id)
            if not claimed:
                if claim_err and str(claim_err).startswith("worker_admission:"):
                    return self._admission_denied(conn, job_id, worker_id, str(claim_err))
                return self._claim_skipped(conn, job_id, worker_id)

            wm.heartbeat(inflight=count_active_jobs_for_worker(conn, worker_id), status="ONLINE")
            return self._run_claimed(
                conn,
                wm=wm,
                lifecycle=lifecycle,
                job_id=job_id,
                worker_id=worker_id,
                claimed=claimed,
            )
        finally:
            conn.close()

    def _admission_denied(
        self,
        conn: Any,
        job_id: int,
        worker_id: int,
        claim_err: str,
    ) -> dict[str, Any]:
        current = get_job(conn, job_id=job_id)
        trace_for_log = (current or {}).get("trace_id") if current else None
        logger.info(
            "job claim skipped (worker runtime admission)",
            extra=make_log_extra(
                trace_id=trace_for_log,
                job_id=job_id,
                worker_id=worker_id,
                claim_err=claim_err,
            ),
        )
        return {
            "ok": False,
            "claimed": False,
            "job_id": job_id,
            "worker_id": worker_id,
            "message": "worker not accepting new work (pause/drain/capacity)",
            "admission": claim_err,
        }

    def _claim_skipped(self, conn: Any, job_id: int, worker_id: int) -> dict[str, Any]:
        current = get_job(conn, job_id=job_id)
        cur_status = (current or {}).get("status")
        trace_for_log = (current or {}).get("trace_id") if current else None
        logger.info(
            "job claim skipped (not runnable or missing)",
            extra=make_log_extra(
                trace_id=trace_for_log,
                job_id=job_id,
                worker_id=worker_id,
                job_type=(current or {}).get("job_type") if current else None,
                status=cur_status,
            ),
        )
        return {
            "ok": False,
            "claimed": False,
            "job_id": job_id,
            "worker_id": worker_id,
            "message": "job not runnable or missing",
            "current_status": cur_status,
        }

    def _run_claimed(
        self,
        conn: Any,
        *,
        wm: WorkerManager,
        lifecycle: JobLifecycle,
        job_id: int,
        worker_id: int,
        claimed: dict[str, Any],
    ) -> dict[str, Any]:
        run_started_ms = int(time.time() * 1000)
        job_type = str(claimed.get("job_type") or "")
        trace_for_payload = claimed.get("trace_id")
        trace_id_str = str(trace_for_payload) if trace_for_payload not in (None, "") else None
        payload = parse_job_payload(claimed, job_id=job_id, trace_id=trace_id_str)
        trace_id = trace_id_str or new_trace_id("job")
        scope_ns = claimed.get("namespace")
        scope_pk = claimed.get("project_key")
        config_path = str(
            payload.get("config_path")
            or os.getenv("LIVEHOUSE_CONFIG", "configs/livehouse.yaml")
        )
        max_workers = payload.get("max_workers")
        if max_workers is not None:
            try:
                max_workers = int(max_workers)
            except (TypeError, ValueError):
                max_workers = None
        session_id = claimed.get("session_id")
        provider = str(claimed.get("provider") or "ollama")
        model_name = str(claimed.get("model_name") or "")
        set_current_span_attributes(
            **{
                "livehouse.job_id": job_id,
                "livehouse.job_type": job_type,
                "livehouse.trace_id": trace_id,
                "livehouse.worker_id": worker_id,
                "livehouse.provider": provider,
            }
        )

        source_dir, pipeline_session_id = self._resolve_source_dir(
            conn, job_id=job_id, job_type=job_type, session_id=session_id, payload=payload
        )
        enable_checkpoint = bool(payload.get("enable_checkpoint", True))
        force_full_rerun = bool(payload.get("force_full_rerun", False))
        if force_full_rerun:
            enable_checkpoint = False

        try:
            lifecycle.start_pipeline_preprocessing(
                job_id,
                worker_id=worker_id,
                session_id=session_id,
                trace_id=trace_id,
                job_type=job_type,
                **JobLifecycle.claim_fence_kwargs(claimed),
            )
            lifecycle.start_pipeline_inferencing(
                job_id,
                source_dir=source_dir,
                trace_id=trace_id,
                job_type=job_type,
                **JobLifecycle.claim_fence_kwargs(claimed),
            )
            logger.info(
                "job start",
                extra=make_log_extra(
                    trace_id=trace_id,
                    job_id=job_id,
                    session_id=session_id,
                    worker_id=worker_id,
                    provider=provider,
                    model=model_name,
                    status="INFERENCING",
                    job_type=job_type,
                    namespace=scope_ns,
                    project_key=scope_pk,
                ),
            )
            runner = PipelineStageRunner(
                config_path=config_path,
                source_dir=source_dir,
                trace_id=trace_id,
                job_id=job_id,
                worker_id=worker_id,
                session_id=pipeline_session_id,
                score_all_images=bool(payload.get("score_all_images", False)),
                analysis_mode=str(payload.get("analysis_mode") or "livehouse"),
            )
            with long_task_heartbeat(wm, status="ONLINE"), closing(runner):
                if force_full_rerun:
                    runner.reset_for_full_rerun()
                runner.run_prepare_input()
                runner.run_stage1_filter(
                    max_workers=max_workers, enable_checkpoint=enable_checkpoint
                )
                runner.run_stage2_fast_score(max_workers=max_workers)
                runner.run_stage3_vlm(
                    max_workers=max_workers, conn=None, enable_checkpoint=enable_checkpoint
                )
                with _artifact_publish_lock(source_dir):
                    lifecycle.assert_active_claim(job_id, claimed)
                    write_out = runner.run_write_artifact()
                    lifecycle.assert_active_claim(job_id, claimed)

            pipeline_result = {"artifact_paths": write_out.get("artifact_paths") or {}}

            # Outcome ledger only (jobs already progressed via lifecycle.* above).
            if job_type == "ANALYZE_SESSION" and pipeline_session_id is not None:
                lifecycle.assert_active_claim(job_id, claimed)
                finalize_session_if_needed(conn, pipeline_session_id)

            total_latency_ms = max(0, int(time.time() * 1000) - run_started_ms)
            generated_at = int(time.time())
            ap = (
                (pipeline_result or {}).get("artifact_paths")
                if isinstance(pipeline_result, dict)
                else None
            ) or {}
            succeed_payload = build_success_artifact_event_payload(
                base=build_executor_success_base(
                    worker_id=worker_id,
                    session_id=session_id,
                    source_dir=source_dir,
                    trace_id=trace_id,
                    job_type=job_type,
                ),
                analysis_results_path=ap.get("analysis_results"),
                preview_html_path=ap.get("preview_html"),
                folder_galleries=list(ap.get("folder_galleries") or []),
                launch_scripts=list(ap.get("launch_scripts") or []),
                generated_at=generated_at,
            )
            lifecycle.succeed(
                job_id,
                total_latency_ms=total_latency_ms,
                payload=succeed_payload,
                **JobLifecycle.claim_fence_kwargs(claimed),
            )
            # CLIP index for Gallery similar / future hybrid corpus (best-effort).
            try:
                from services.embedding_service import maybe_index_session_after_analyze

                maybe_index_session_after_analyze(conn, pipeline_session_id)
            except Exception:
                logger.debug("embed index-on-analyze skipped", exc_info=True)
            prewarm_task_id = enqueue_gallery_cinestill_prewarm(
                force=True,
                analysis_results_path=ap.get("analysis_results"),
                source_dir=source_dir,
            )
            wm.heartbeat(inflight=count_active_jobs_for_worker(conn, worker_id), status="ONLINE")
            logger.info(
                "job succeeded",
                extra=make_log_extra(
                    trace_id=trace_id,
                    job_id=job_id,
                    session_id=session_id,
                    worker_id=worker_id,
                    provider=provider,
                    model=model_name,
                    status="SUCCEEDED",
                    latency_ms=total_latency_ms,
                    job_type=job_type,
                    namespace=scope_ns,
                    project_key=scope_pk,
                ),
            )
            return {
                "ok": True,
                "job_id": job_id,
                "worker_id": worker_id,
                "status": "SUCCEEDED",
                "session_id": session_id,
                "source_dir": source_dir,
                "total_latency_ms": total_latency_ms,
                "job_type": job_type,
                "primary_artifact": succeed_payload.get("primary_artifact"),
                "artifacts": succeed_payload.get("artifacts"),
                "gallery_film_prewarm_task_id": prewarm_task_id,
            }
        except ClaimFenceError as fence_exc:
            logger.warning(
                "job terminal write fenced (stale claim)",
                extra=make_log_extra(
                    job_id=job_id,
                    worker_id=worker_id,
                    trace_id=trace_id,
                    error=str(fence_exc),
                ),
            )
            return {
                "ok": False,
                "claimed": True,
                "fenced": True,
                "job_id": job_id,
                "worker_id": worker_id,
                "message": str(fence_exc),
            }
        except Exception as exc:
            self._record_pipeline_failure(
                wm=wm,
                conn=conn,
                lifecycle=lifecycle,
                job_id=job_id,
                worker_id=worker_id,
                session_id=session_id,
                trace_id=trace_id,
                provider=provider,
                model_name=model_name,
                job_type=job_type,
                run_started_ms=run_started_ms,
                exc=exc,
                namespace=scope_ns,
                project_key=scope_pk,
                claimed=claimed,
            )
            raise

    def _resolve_source_dir(
        self,
        conn: Any,
        *,
        job_id: int,
        job_type: str,
        session_id: Any,
        payload: dict[str, Any],
    ) -> tuple[str | None, int | None]:
        if job_type == "ANALYZE_SESSION":
            if session_id is None:
                raise ValueError(f"job {job_id} ANALYZE_SESSION missing session_id")
            pipeline_session_id = int(session_id)
            session_row = conn.execute(
                "SELECT previews_dir FROM sessions WHERE id = ?",
                (pipeline_session_id,),
            ).fetchone()
            if session_row is None:
                raise FileNotFoundError(
                    f"ANALYZE_SESSION job {job_id}: session id {session_id!r} not found in DB"
                )
            previews_dir = str(session_row["previews_dir"] or "").strip()
            if not previews_dir:
                raise FileNotFoundError(
                    f"ANALYZE_SESSION job {job_id}: session {session_id} has empty previews_dir"
                )
            previews_path = Path(previews_dir)
            if not previews_path.is_dir():
                raise FileNotFoundError(
                    f"ANALYZE_SESSION job {job_id}: previews_dir is not a directory or is inaccessible: "
                    f"{previews_dir!r} (resolved: {previews_path.resolve()})"
                )
            return previews_dir, pipeline_session_id
        if job_type == "ANALYZE_PATH":
            sd = payload.get("source_dir")
            if not sd:
                raise ValueError(f"ANALYZE_PATH job {job_id}: missing payload.source_dir")
            source_dir = str(sd).strip()
            if not source_dir:
                raise ValueError(f"ANALYZE_PATH job {job_id}: payload.source_dir is blank")
            src_path = Path(source_dir)
            if not src_path.is_dir():
                raise FileNotFoundError(
                    f"ANALYZE_PATH job {job_id}: source_dir is not a directory or is inaccessible: "
                    f"{source_dir!r} (resolved: {src_path.resolve()})"
                )
            return source_dir, None
        raise ValueError(f"unsupported job_type for pipeline executor: {job_type}")

    def _record_pipeline_failure(
        self,
        *,
        wm: WorkerManager,
        lifecycle: JobLifecycle,
        job_id: int,
        worker_id: int,
        session_id: Any,
        trace_id: str,
        provider: str,
        model_name: str,
        job_type: str,
        run_started_ms: int,
        exc: BaseException,
        namespace: Any = None,
        project_key: Any = None,
        conn: Any | None = None,
        claimed: dict[str, Any] | None = None,
    ) -> None:
        error_name = type(exc).__name__
        error_message = str(exc)[:500]
        bucket = classify_exception(exc)
        fail_payload = {
            "worker_id": worker_id,
            "job_type": job_type,
            "error_class": bucket,
        }
        fence = JobLifecycle.claim_fence_kwargs(claimed) if claimed else {}
        try:
            if bucket == "permanent":
                lifecycle.fail_permanent(
                    job_id,
                    error_code=error_name,
                    error_message=error_message,
                    payload=fail_payload,
                    **fence,
                )
                log_status = "FAILED_PERMANENT"
            else:
                log_status = lifecycle.fail_retryable(
                    job_id,
                    error_code=error_name,
                    error_message=error_message,
                    payload=fail_payload,
                    **fence,
                )
        except ClaimFenceError as fence_exc:
            logger.warning(
                "job failure write fenced (stale claim)",
                extra=make_log_extra(
                    job_id=job_id,
                    worker_id=worker_id,
                    trace_id=trace_id,
                    error=str(fence_exc),
                ),
            )
            return
        if conn is not None:
            live = count_active_jobs_for_worker(conn, worker_id)
        else:
            c2 = brain_connect()
            try:
                live = count_active_jobs_for_worker(c2, worker_id)
            finally:
                c2.close()
        wm.heartbeat(inflight=live, status="ERROR")
        logger.error(
            "job failed",
            extra=make_log_extra(
                trace_id=trace_id,
                job_id=job_id,
                session_id=session_id,
                worker_id=worker_id,
                provider=provider,
                model=model_name,
                status=log_status,
                latency_ms=max(0, int(time.time() * 1000) - run_started_ms),
                error_code=error_name,
                job_type=job_type,
                namespace=namespace,
                project_key=project_key,
            ),
        )
