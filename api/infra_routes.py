"""Infra-oriented API routes for jobs/workers/providers/metrics.

These endpoints read/write the same SQLite ``jobs`` / ``workers`` SSOT as Celery executors
(``services/job_executor.py``). This module is **not** a parallel stack—only HTTP admin/ops on the main path.
"""
from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from services.job_timeline import build_job_timeline, project_scope, with_attempts
from utils.http_security import require_ops_auth

router = APIRouter()


class InfraJobActionResponse(BaseModel):
    ok: bool
    job_id: int
    status: str | None = None
    message: str | None = None


class InfraJobListResponse(BaseModel):
    count: int
    offset: int
    limit: int
    items: list[dict[str, Any]]


class InfraJobEvent(BaseModel):
    id: int
    job_id: int
    from_status: str | None = None
    to_status: str | None = None
    created_at: int
    message: str | None = None
    payload_json: str | None = None


class InfraProjectScope(BaseModel):
    """Resolved platform scope for the anchor job (``jobs.namespace`` / ``jobs.project_key``)."""

    namespace: str = Field(default="default", description="Logical partition within one deployment (default ``default``).")
    project_key: str = Field(default="default", description="Product or tenant label within the namespace (default ``default``).")


class InfraJobDetailResponse(BaseModel):
    job: dict[str, Any]
    events: list[InfraJobEvent]
    model_runs: list[dict[str, Any]] = Field(default_factory=list)
    artifacts: list[dict[str, Any]] = Field(default_factory=list)
    primary_artifact: dict[str, Any] | None = None
    project_scope: InfraProjectScope


class InfraTimelineTimeWindow(BaseModel):
    """Unix-seconds span covering displayed spans (rough wall-clock for the waterfall)."""

    t0: int
    t1: int
    width_seconds: int


class InfraTimelineSpan(BaseModel):
    id: str
    kind: str
    ts: int
    label: str
    from_status: str | None = None
    to_status: str | None = None
    duration_ms: int | None = None
    queue_wait_ms: int | None = None
    meta: dict[str, Any] = Field(default_factory=dict)


class InfraJobTimelineResponse(BaseModel):
    """Aggregated per-job view for a console timeline."""

    job: dict[str, Any]
    project_scope: InfraProjectScope
    trace_id: str | None = None
    related_job_ids: list[int] = Field(default_factory=list)
    events: list[dict[str, Any]]
    model_runs: list[dict[str, Any]] = Field(default_factory=list)
    artifacts: list[dict[str, Any]] = Field(default_factory=list)
    primary_artifact: dict[str, Any] | None = None
    worker: dict[str, Any] | None = None
    context: dict[str, Any] = Field(default_factory=dict)
    spans: list[InfraTimelineSpan] = Field(default_factory=list)
    time_window: InfraTimelineTimeWindow
    job_relationships: dict[str, Any] = Field(default_factory=dict)
    job_graph: dict[str, Any] = Field(default_factory=dict)
class InfraTraceLookupResponse(InfraJobTimelineResponse):
    """Same payload as a single-job timeline, plus trace-wide ids for linking."""

    anchor_job_id: int
    job_ids: list[int] = Field(default_factory=list)


class InfraWorkersResponse(BaseModel):
    count: int
    items: list[dict[str, Any]]
    broker: dict[str, Any] = Field(default_factory=dict)
    unmatched_broker_workers: list[dict[str, Any]] = Field(default_factory=list)


class InfraWorkerPoolsResponse(BaseModel):
    """Executor pool routing snapshot (logical isolation model; Celery broker unchanged)."""

    routing_executor_classes: list[str]
    known_executor_classes: list[str]
    executor_pool_headroom: dict[str, Any]
    workers_by_executor_pool: list[dict[str, Any]]


class InfraWorkerActionResponse(BaseModel):
    """Result of control-plane actions on a worker row (pause / resume / drain)."""

    ok: bool
    worker_id: int
    status: str | None = None
    from_status: str | None = None
    message: str | None = None


class InfraProviderItem(BaseModel):
    name: str
    enabled: bool
    endpoint: str | None = None
    model_name: str | None = None
    fallback_model_name: str | None = None
    runtime: dict[str, Any] | None = None
    display_name: str | None = None
    description: str | None = None
    supports_remote_endpoint: bool | None = None


class InfraProvidersResponse(BaseModel):
    active_provider: str
    providers: list[InfraProviderItem]


class InfraMetricsResponse(BaseModel):
    jobs: dict[str, Any]
    queue_backlog: dict[str, Any]
    workers: dict[str, Any]
    model_runs: dict[str, Any] = Field(default_factory=dict)
    providers: list[dict[str, Any]]
    inference_latency: dict[str, Any]
    latency: dict[str, Any] = Field(default_factory=dict)
    slo: dict[str, Any] = Field(default_factory=dict)
    inference_queue: dict[str, Any] = Field(default_factory=dict)
    metrics_authority: dict[str, Any] = Field(default_factory=dict)
    inference_from_database: dict[str, Any] = Field(default_factory=dict)
    runtime_snapshots: dict[str, Any] = Field(default_factory=dict)
    stage3_fast_first_routing: dict[str, Any] = Field(default_factory=dict)


class InfraMetricsHistoryResponse(BaseModel):
    """Server-persisted control-plane time-series so trends survive page reloads."""

    count: int
    window_sec: int
    points: list[dict[str, Any]]


class InfraBrainDashboardResponse(BaseModel):
    """SQLite ledger overview: table cardinalities, sessions, photos (ingest/outcome SSOT)."""

    db_path: str
    table_counts: dict[str, int] = Field(default_factory=dict)
    photos_by_status: dict[str, int] = Field(default_factory=dict)
    jobs_by_type: dict[str, int] = Field(default_factory=dict)
    sessions: list[dict[str, Any]] = Field(default_factory=list)
    photos: list[dict[str, Any]] = Field(default_factory=list)
    limits: dict[str, int] = Field(default_factory=dict)


class InfraRuntimeEventItem(BaseModel):
    id: int
    job_id: int
    from_status: str | None = None
    to_status: str | None = None
    created_at: int
    message: str | None = None
    stage_name: str | None = None
    worker_id: int | None = None
    worker_name: str | None = None
    trace_id: str | None = None


class InfraStageFlowItem(BaseModel):
    stage_key: str
    status: str
    count: int
    avg_latency_ms: int | None = None


class InfraRuntimeStreamResponse(BaseModel):
    """Recent orchestration events + per-stage job counts for the Brain control plane."""

    events: list[InfraRuntimeEventItem]
    stages: list[InfraStageFlowItem]
    retries_recent: list[InfraRuntimeEventItem] = Field(default_factory=list)


def _with_conn() -> Any:
    from utils.luma_brain import brain_connect

    return brain_connect()


@router.get("/api/infra/jobs", response_model=InfraJobListResponse)
def infra_list_jobs(
    status: list[str] | None = Query(default=None),
    job_type: str | None = Query(default=None),
    worker_id: int | None = Query(default=None),
    session_id: int | None = Query(default=None),
    trace_id: str | None = Query(default=None, description="Substring match on jobs.trace_id"),
    namespace: str | None = Query(
        default=None,
        description="Filter jobs to this platform namespace; omit to list all (legacy behavior).",
    ),
    project_key: str | None = Query(
        default=None,
        description="Filter jobs to this project key within a namespace; combine with namespace for full scope.",
    ),
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
):
    from utils.luma_brain import list_jobs

    conn = _with_conn()
    try:
        items = list_jobs(
            conn,
            statuses=status or None,
            job_type=job_type,
            worker_id=worker_id,
            session_id=session_id,
            trace_id=trace_id,
            namespace=namespace,
            project_key=project_key,
            limit=limit,
            offset=offset,
        )
        return {
            "count": len(items),
            "offset": offset,
            "limit": limit,
            "items": items,
        }
    finally:
        conn.close()


@router.get("/api/infra/jobs/{job_id}", response_model=InfraJobDetailResponse)
def infra_get_job(job_id: int):
    from utils.luma_brain import enrich_job_with_success_artifacts, get_job, list_model_runs_for_job

    conn = _with_conn()
    try:
        job = get_job(conn, job_id=job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        job = enrich_job_with_success_artifacts(conn, job)
        events = conn.execute(
            """
            SELECT id, job_id, from_status, to_status, created_at, message, payload_json
            FROM job_events
            WHERE job_id = ?
            ORDER BY created_at ASC, id ASC
            LIMIT 1000
            """,
            (job_id,),
        ).fetchall()
        model_runs = with_attempts(conn, list_model_runs_for_job(conn, job_id=job_id, limit=100))
        for mr in model_runs:
            mr["scope_namespace"] = job.get("namespace")
            mr["scope_project_key"] = job.get("project_key")
        arts = job.get("output_artifacts")
        arts_list = [a for a in arts] if isinstance(arts, list) else []
        prim = job.get("primary_artifact") if isinstance(job.get("primary_artifact"), dict) else None
        return {
            "job": job,
            "project_scope": project_scope(job),
            "events": [dict(r) for r in events],
            "model_runs": model_runs,
            "artifacts": [a for a in arts_list if isinstance(a, dict)],
            "primary_artifact": prim,
        }
    finally:
        conn.close()


@router.get(
    "/api/infra/jobs/{job_id}/timeline",
    response_model=InfraJobTimelineResponse,
)
def infra_get_job_timeline(job_id: int):
    """
    One consolidated view: job row, job_events, model_runs, output artifacts, worker,
    and a merged, sorted ``spans`` list for a simple UI waterfall.
    """
    conn = _with_conn()
    try:
        body = build_job_timeline(conn, job_id=job_id)
        if body is None:
            raise HTTPException(status_code=404, detail="job not found")
        return body
    finally:
        conn.close()


@router.get(
    "/api/infra/traces/{trace_id}",
    response_model=InfraTraceLookupResponse,
)
def infra_get_trace_by_id(trace_id: str):
    """
    Resolve a distributed ``trace_id`` to the anchor (lowest) job in that trace and
    return the same payload as ``GET .../jobs/{job_id}/timeline`` plus ``job_ids`` / ``anchor_job_id``.
    """
    from utils.luma_brain import list_job_ids_by_trace_id

    raw = (trace_id or "").strip()
    if not raw:
        raise HTTPException(status_code=404, detail="trace not found")
    conn = _with_conn()
    try:
        jids = list_job_ids_by_trace_id(conn, trace_id=raw)
        if not jids:
            raise HTTPException(status_code=404, detail="trace not found")
        anchor = jids[0]
        body = build_job_timeline(conn, job_id=anchor)
        if body is None:
            raise HTTPException(status_code=404, detail="job not found")
        return {
            **body,
            "anchor_job_id": int(anchor),
            "job_ids": jids,
        }
    finally:
        conn.close()


@router.get("/api/infra/jobs/{job_id}/stages")
def infra_get_job_stages(job_id: int):
    """
    List all jobs in a **stage group**: same ``root_job_id`` (or the given id as root).
    Use for ``PIPELINE_STAGE`` linear graphs; legacy single jobs return a one-row list.
    """
    from utils.luma_brain import get_job, list_jobs_for_stage_group

    conn = _with_conn()
    try:
        job = get_job(conn, job_id=job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        root = job.get("root_job_id")
        if root is None:
            root = int(job["id"])
        else:
            root = int(root)
        items = list_jobs_for_stage_group(conn, root_job_id=root)
        return {
            "root_job_id": root,
            "requested_job_id": job_id,
            "count": len(items),
            "items": items,
        }
    finally:
        conn.close()


@router.post("/api/infra/jobs/{job_id}/retry", response_model=InfraJobActionResponse)
def infra_retry_job(job_id: int, _ops: None = Depends(require_ops_auth)):
    """
    Manual retry: re-queue with **attempt reset to 0** and cleared worker claim / errors.

    Allowed from ``DEAD_LETTERED``, ``FAILED_RETRYABLE``, ``FAILED_PERMANENT``, ``SUCCEEDED``,
    ``CANCELLED``. Not allowed from ``QUEUED`` or in-flight active states.
    """
    from utils.luma_brain import get_job, manual_retry_job

    conn = _with_conn()
    try:
        out = manual_retry_job(conn, job_id=job_id, source="infra_api")
        if not out["ok"]:
            if out.get("message") == "job not found":
                raise HTTPException(status_code=404, detail="job not found")
            raise HTTPException(status_code=400, detail=out.get("message") or "retry not allowed")
        updated = get_job(conn, job_id=job_id)
        return {
            "ok": True,
            "job_id": job_id,
            "status": (updated or {}).get("status"),
            "message": out.get("message"),
        }
    finally:
        conn.close()


@router.post("/api/infra/jobs/{job_id}/cancel", response_model=InfraJobActionResponse)
def infra_cancel_job(job_id: int, _ops: None = Depends(require_ops_auth)):
    from utils.luma_brain import get_job, update_job_status

    conn = _with_conn()
    try:
        job = get_job(conn, job_id=job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        cur = str(job.get("status") or "")
        if cur in {"SUCCEEDED", "FAILED_PERMANENT", "DEAD_LETTERED", "CANCELLED"}:
            return {"ok": True, "job_id": job_id, "status": cur, "message": "job already terminal"}
        update_job_status(
            conn,
            job_id=job_id,
            to_status="CANCELLED",
            message="manual cancel from infra api",
            payload={"source": "infra_api"},
        )
        updated = get_job(conn, job_id=job_id)
        return {"ok": True, "job_id": job_id, "status": (updated or {}).get("status")}
    finally:
        conn.close()


@router.get("/api/infra/worker-pools", response_model=InfraWorkerPoolsResponse)
def infra_worker_pools():
    """
    Logical **executor pools**: remaining admission slots per routing class (``workers.capacity`` minus live
    pipeline-active ``jobs`` on ONLINE workers), plus SSOT worker rows grouped by ``workers.worker_type``.
    Operators set ``LIVEHOUSE_EXECUTOR_CLASS`` on Celery workers; jobs derive a required pool from job type /
    stage (see ``utils.worker_pools`` module doc).
    """
    from utils.worker_pools import JOB_ROUTING_EXECUTOR_CLASSES, KNOWN_EXECUTOR_CLASSES
    from utils.luma_brain import executor_pool_headroom_for_dispatch

    conn = _with_conn()
    try:
        headroom = executor_pool_headroom_for_dispatch(conn)
        rows = conn.execute(
            """
            SELECT COALESCE(NULLIF(TRIM(worker_type), ''), '(blank)') AS executor_pool, COUNT(*) AS c
            FROM workers
            GROUP BY COALESCE(NULLIF(TRIM(worker_type), ''), '(blank)')
            ORDER BY executor_pool ASC
            """
        ).fetchall()
        return {
            "routing_executor_classes": list(JOB_ROUTING_EXECUTOR_CLASSES),
            "known_executor_classes": list(KNOWN_EXECUTOR_CLASSES),
            "executor_pool_headroom": headroom,
            "workers_by_executor_pool": [dict(r) for r in rows],
        }
    finally:
        conn.close()


@router.get("/api/infra/workers", response_model=InfraWorkersResponse)
def infra_list_workers():
    from infra.celery_inspect import celery_worker_inspect_snapshot, enrich_worker_rows_with_broker
    from utils.luma_brain import mark_stale_workers_offline

    conn = _with_conn()
    try:
        mark_stale_workers_offline(conn)
        rows = conn.execute(
            """
            SELECT id, worker_name, worker_type, status, last_heartbeat, capacity, inflight, created_at, updated_at
            FROM workers
            ORDER BY updated_at DESC, id DESC
            LIMIT 1000
            """
        ).fetchall()
        items = [dict(r) for r in rows]
        broker_snap = celery_worker_inspect_snapshot()
        enriched, unmatched = enrich_worker_rows_with_broker(items, broker_snap)
        return {
            "count": len(enriched),
            "items": enriched,
            "broker": {
                "celery_unavailable": bool(broker_snap.get("celery_unavailable")),
                "worker_count": int(broker_snap.get("worker_count") or 0),
                "error": broker_snap.get("error"),
            },
            "unmatched_broker_workers": unmatched,
        }
    finally:
        conn.close()


@router.post("/api/infra/workers/{worker_id}/pause", response_model=InfraWorkerActionResponse)
def infra_worker_pause(worker_id: int, _ops: None = Depends(require_ops_auth)):
    """
    Set worker to ``PAUSED``: no new job claims; existing inflight work should finish or be requeued
    by maintenance if the process dies. Heartbeat does not override this state.
    """
    from utils.luma_brain import set_worker_control_status

    conn = _with_conn()
    try:
        out = set_worker_control_status(conn, worker_id=worker_id, to_status="PAUSED")
        if not out["ok"]:
            if out.get("message") == "worker not found":
                raise HTTPException(status_code=404, detail="worker not found")
            raise HTTPException(status_code=400, detail=out.get("message") or "pause failed")
        return out
    finally:
        conn.close()


@router.post("/api/infra/workers/{worker_id}/resume", response_model=InfraWorkerActionResponse)
def infra_worker_resume(worker_id: int, _ops: None = Depends(require_ops_auth)):
    """Set worker to ``ONLINE`` (new claims and dispatch headroom allowed when capacity permits)."""
    from utils.luma_brain import set_worker_control_status

    conn = _with_conn()
    try:
        out = set_worker_control_status(conn, worker_id=worker_id, to_status="ONLINE")
        if not out["ok"]:
            if out.get("message") == "worker not found":
                raise HTTPException(status_code=404, detail="worker not found")
            raise HTTPException(status_code=400, detail=out.get("message") or "resume failed")
        return out
    finally:
        conn.close()


@router.post("/api/infra/workers/{worker_id}/drain", response_model=InfraWorkerActionResponse)
def infra_worker_drain(worker_id: int, _ops: None = Depends(require_ops_auth)):
    """
    Set worker to ``DRAINING``: do not claim new work; run existing inflight to completion.
    Dispatch/headroom count only ``ONLINE`` capacity, so this worker stops receiving new ``run_job`` work.
    """
    from utils.luma_brain import set_worker_control_status

    conn = _with_conn()
    try:
        out = set_worker_control_status(conn, worker_id=worker_id, to_status="DRAINING")
        if not out["ok"]:
            if out.get("message") == "worker not found":
                raise HTTPException(status_code=404, detail="worker not found")
            raise HTTPException(status_code=400, detail=out.get("message") or "drain failed")
        return out
    finally:
        conn.close()


@router.get("/api/infra/providers", response_model=InfraProvidersResponse)
def infra_list_providers():
    from inference.providers.registry import build_providers_catalog
    from utils.config_loader import ConfigLoader

    cfg = ConfigLoader.load()
    model_cfg = cfg.get("model", {}) if isinstance(cfg, dict) else {}
    active = str(model_cfg.get("provider", "ollama")).strip().lower()
    return build_providers_catalog(model_cfg, active_provider=active)


@router.get("/api/infra/runtime-stream", response_model=InfraRuntimeStreamResponse)
def infra_runtime_stream(events_limit: int = Query(default=80, ge=1, le=500)):
    """
    Recent ``job_events`` (newest last) plus per-stage job status aggregates for the runtime UI.
    """
    conn = _with_conn()
    try:
        ev_rows = conn.execute(
            """
            SELECT je.id, je.job_id, je.from_status, je.to_status, je.created_at, je.message,
                   j.stage_name, j.trace_id, j.worker_id, w.worker_name
            FROM job_events je
            LEFT JOIN jobs j ON j.id = je.job_id
            LEFT JOIN workers w ON w.id = j.worker_id
            ORDER BY je.created_at DESC, je.id DESC
            LIMIT ?
            """,
            (events_limit,),
        ).fetchall()
        events = [dict(r) for r in reversed(ev_rows)]

        stage_rows = conn.execute(
            """
            SELECT
              COALESCE(NULLIF(TRIM(stage_name), ''), NULLIF(TRIM(job_type), ''), '(legacy)') AS stage_key,
              status,
              COUNT(*) AS c,
              AVG(CASE WHEN total_latency_ms IS NOT NULL THEN total_latency_ms END) AS avg_latency_ms
            FROM jobs
            GROUP BY stage_key, status
            ORDER BY stage_key ASC, status ASC
            """
        ).fetchall()
        stages: list[dict[str, Any]] = []
        for r in stage_rows:
            avg = r["avg_latency_ms"]
            stages.append(
                {
                    "stage_key": str(r["stage_key"]),
                    "status": str(r["status"]),
                    "count": int(r["c"]),
                    "avg_latency_ms": int(round(avg)) if avg is not None else None,
                }
            )

        retry_rows = conn.execute(
            """
            SELECT je.id, je.job_id, je.from_status, je.to_status, je.created_at, je.message,
                   j.stage_name, j.trace_id, j.worker_id, w.worker_name
            FROM job_events je
            LEFT JOIN jobs j ON j.id = je.job_id
            LEFT JOIN workers w ON w.id = j.worker_id
            WHERE LOWER(COALESCE(je.message, '')) LIKE '%retry%'
               OR (je.to_status = 'QUEUED' AND je.from_status IN ('FAILED_RETRYABLE', 'DEAD_LETTERED'))
            ORDER BY je.created_at DESC, je.id DESC
            LIMIT 12
            """,
        ).fetchall()
        retries_recent = [dict(r) for r in reversed(retry_rows)]

        return {
            "events": events,
            "stages": stages,
            "retries_recent": retries_recent,
        }
    finally:
        conn.close()


@router.get("/api/infra/brain", response_model=InfraBrainDashboardResponse)
def infra_brain_dashboard(
    sessions_limit: int = Query(default=25, ge=1, le=200),
    photos_limit: int = Query(default=50, ge=1, le=500),
):
    """
    Read-only snapshot of ``luma_brain.db``: per-table row counts, ``photos`` / ``sessions`` samples.

    For job/worker queue metrics use ``GET /api/infra/metrics``; for a single job use timeline APIs.
    """
    from utils.luma_brain import collect_brain_dashboard

    conn = _with_conn()
    try:
        return collect_brain_dashboard(
            conn, sessions_limit=sessions_limit, photos_limit=photos_limit
        )
    finally:
        conn.close()


_PIPELINE_ACTIVE_STATUSES = frozenset(
    {"CLAIMED", "PREPROCESSING", "INFERENCING", "POSTPROCESSING"}
)


def _build_metric_sample(
    metrics: dict[str, Any],
    *,
    active_jobs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compact, persistable point derived from a full metrics snapshot (real values only)."""
    by_status = ((metrics.get("jobs") or {}).get("by_status")) or {}
    admission = ((metrics.get("workers") or {}).get("pipeline_admission")) or {}
    latency = ((metrics.get("latency") or {}).get("total_latency_ms")) or {}
    iq = (metrics.get("inference_queue") or {}) if isinstance(metrics.get("inference_queue"), dict) else {}

    inflight = int(admission.get("total_inflight") or 0)
    capacity = int(admission.get("total_capacity") or 0)
    util_pct: int | None
    if capacity > 0:
        util_pct = min(100, round(inflight / capacity * 100))
    elif inflight > 0:
        util_pct = 100
    else:
        util_pct = None

    running = sum(int(by_status.get(s) or 0) for s in _PIPELINE_ACTIVE_STATUSES)
    failed_total = (
        int(by_status.get("FAILED_RETRYABLE") or 0)
        + int(by_status.get("FAILED_PERMANENT") or 0)
        + int(by_status.get("DEAD_LETTERED") or 0)
    )

    # Prefer real Apple GPU residency; fall back to busy-time estimate for archive continuity.
    gpu_util = iq.get("gpu_util")
    if gpu_util is None:
        gpu_util = iq.get("gpu_util_estimate_30s")
    try:
        gpu_util_f = float(gpu_util) if gpu_util is not None else None
    except (TypeError, ValueError):
        gpu_util_f = None
    if gpu_util_f is not None:
        gpu_util_f = max(0.0, min(1.0, gpu_util_f))

    sample: dict[str, Any] = {
        "queued": int(by_status.get("QUEUED") or 0),
        "running": running,
        "failed_total": failed_total,
        "succeeded_cumulative": int(by_status.get("SUCCEEDED") or 0),
        "util_pct": util_pct,
        "p50_ms": latency.get("p50"),
        "p95_ms": latency.get("p95"),
        "gpu_util": gpu_util_f,
        "gpu_util_source": iq.get("gpu_util_source") or ("estimate" if gpu_util_f is not None else "none"),
        "gpu_power_w": iq.get("gpu_power_w"),
        "gpu_freq_mhz": iq.get("gpu_freq_mhz"),
        "img_per_sec": iq.get("throughput_img_per_sec_30s"),
        "vlm_active": iq.get("active_workers"),
        "vlm_max_inflight": iq.get("max_inflight"),
    }
    if active_jobs:
        sample["active_jobs"] = active_jobs[:8]
    return sample


def _list_active_pipeline_jobs(conn: Any, *, limit: int = 8) -> list[dict[str, Any]]:
    """Compact active-job context for GPU archive annotation (best-effort)."""
    try:
        rows = conn.execute(
            """
            SELECT j.id AS job_id, j.job_type, j.status, j.session_id,
                   s.session_key, s.previews_dir
            FROM jobs j
            LEFT JOIN sessions s ON s.id = j.session_id
            WHERE j.status IN ('CLAIMED', 'PREPROCESSING', 'INFERENCING', 'POSTPROCESSING')
            ORDER BY j.id DESC
            LIMIT ?
            """,
            (max(1, min(int(limit), 16)),),
        ).fetchall()
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for r in rows:
        item: dict[str, Any] = {
            "job_id": int(r["job_id"]),
            "job_type": r["job_type"],
            "status": r["status"],
        }
        if r["session_id"] is not None:
            item["session_id"] = int(r["session_id"])
        if r["session_key"]:
            item["session_key"] = str(r["session_key"])
        if r["previews_dir"]:
            # Keep basename only — full paths bloat the archive payload.
            from pathlib import Path

            item["session_label"] = Path(str(r["previews_dir"])).parent.name or str(r["previews_dir"])
        out.append(item)
    return out


@router.get("/api/infra/metrics/history", response_model=InfraMetricsHistoryResponse)
def infra_metrics_history(
    window_sec: int = Query(default=3600, ge=60, le=604800),
    limit: int = Query(default=240, ge=1, le=2000),
):
    """
    Recent persisted control-plane samples (oldest first) with derived ``throughput_per_min``.

    Samples are written opportunistically (throttled) by ``GET /api/infra/metrics``.
    Newer samples also carry ``gpu_util`` / ``gpu_util_source`` for the archived GPU dashboard.
    """
    import time

    from utils.luma_brain import list_infra_metric_samples

    conn = _with_conn()
    try:
        now = int(time.time())
        rows = list_infra_metric_samples(conn, since_sec=now - int(window_sec), limit=limit)
    finally:
        conn.close()

    points: list[dict[str, Any]] = []
    prev: dict[str, Any] | None = None
    for r in rows:
        tput: float | None = None
        if prev is not None:
            dt = int(r["ts"]) - int(prev["ts"])
            delta = int(r.get("succeeded_cumulative") or 0) - int(prev.get("succeeded_cumulative") or 0)
            if dt > 0 and delta >= 0:
                tput = round(delta / dt * 60, 1)
        points.append({**r, "throughput_per_min": tput})
        prev = r
    return {"count": len(points), "window_sec": int(window_sec), "points": points}


@router.get("/api/infra/metrics/gpu-history", response_model=InfraMetricsHistoryResponse)
def infra_metrics_gpu_history(
    window_sec: int = Query(default=86400, ge=60, le=604800),
    limit: int = Query(default=720, ge=1, le=2000),
):
    """
    Archived GPU / VLM serving curve (oldest first).

    Same underlying samples as ``/metrics/history``, trimmed to GPU-relevant fields plus
    active-job annotations captured at sample time. Requires the Infra UI (or any client)
    to keep polling ``GET /api/infra/metrics`` while a session runs so points are written.
    """
    import time

    from utils.luma_brain import list_infra_metric_samples

    conn = _with_conn()
    try:
        now = int(time.time())
        rows = list_infra_metric_samples(conn, since_sec=now - int(window_sec), limit=limit)
    finally:
        conn.close()

    points: list[dict[str, Any]] = []
    for r in rows:
        gpu = r.get("gpu_util")
        try:
            gpu_f = float(gpu) if gpu is not None else None
        except (TypeError, ValueError):
            gpu_f = None
        points.append(
            {
                "ts": int(r["ts"]),
                "gpu_util": gpu_f,
                "gpu_util_source": r.get("gpu_util_source"),
                "gpu_power_w": r.get("gpu_power_w"),
                "gpu_freq_mhz": r.get("gpu_freq_mhz"),
                "img_per_sec": r.get("img_per_sec"),
                "vlm_active": r.get("vlm_active"),
                "vlm_max_inflight": r.get("vlm_max_inflight"),
                "running": r.get("running"),
                "queued": r.get("queued"),
                "util_pct": r.get("util_pct"),
                "active_jobs": r.get("active_jobs") or [],
            }
        )
    return {"count": len(points), "window_sec": int(window_sec), "points": points}


@router.get("/api/infra/metrics", response_model=InfraMetricsResponse)
def infra_metrics(
    namespace: str | None = Query(
        default=None,
        description="When set, job and model_runs SQL aggregates are limited to this namespace (default='default' if omitted in DB).",
    ),
    project_key: str | None = Query(
        default=None,
        description="Optional; combine with namespace to scope to one logical product.",
    ),
):
    from infra.metrics import collect_infra_metrics

    conn = _with_conn()
    try:
        metrics = collect_infra_metrics(conn, namespace=namespace, project_key=project_key)
        # Persist a compact, global time-series sample (throttled) so trends survive reloads.
        # Best-effort only; never let sampling break the read path.
        if namespace is None and project_key is None:
            try:
                from utils.luma_brain import record_infra_metric_sample

                active = _list_active_pipeline_jobs(conn)
                # 7d retain so a session GPU curve is still reviewable the next day.
                record_infra_metric_sample(
                    conn,
                    payload=_build_metric_sample(metrics, active_jobs=active),
                    retain_sec=7 * 86400,
                )
            except Exception:
                pass
        return metrics
    finally:
        conn.close()


@router.get("/api/infra/cost")
def infra_cost(
    window_hours: float = Query(
        default=168.0, ge=0.5, le=8760.0, description="Lookback window in hours; default 7 days"
    ),
    input_usd_per_mtok: float = Query(
        default=0.5, ge=0.0, le=10_000.0, description="Pricing: USD per 1M prompt tokens"
    ),
    output_usd_per_mtok: float = Query(
        default=1.5, ge=0.0, le=10_000.0, description="Pricing: USD per 1M completion tokens"
    ),
):
    """Token usage and estimated cost from the ``model_runs`` ledger.

    Cost is **derived at query time** from token counts × the configurable per-million-token
    prices, so re-pricing never requires a DB backfill.  Rows with NULL token columns
    (Ollama without token reporting, or mock provider) contribute to run counts and latency
    aggregates but are excluded from token / cost sums — ``token_coverage_pct`` exposes this gap.

    **Pricing defaults** ($0.50 / $1.50 per MTok input/output) are representative of mid-tier
    commercial APIs for comparison purposes.  Pass ``input_usd_per_mtok=0&output_usd_per_mtok=0``
    for pure GPU-hour attribution (token throughput only).
    """
    import time

    from utils.luma_brain import brain_connect, summarize_model_run_costs

    since_ts = int(time.time()) - int(window_hours * 3600)
    conn = brain_connect()
    try:
        totals_list = summarize_model_run_costs(
            conn,
            since_ts=since_ts,
            input_usd_per_mtok=input_usd_per_mtok,
            output_usd_per_mtok=output_usd_per_mtok,
            group_by_model=False,
        )
        by_model_list = summarize_model_run_costs(
            conn,
            since_ts=since_ts,
            input_usd_per_mtok=input_usd_per_mtok,
            output_usd_per_mtok=output_usd_per_mtok,
            group_by_model=True,
        )
    finally:
        conn.close()

    totals = totals_list[0] if totals_list else {}
    total_runs = int(totals.get("runs") or 0)
    with_tokens = int(totals.get("runs_with_token_usage") or 0)

    return {
        "window_hours": window_hours,
        "since_ts": since_ts,
        "pricing": {
            "input_usd_per_mtok": input_usd_per_mtok,
            "output_usd_per_mtok": output_usd_per_mtok,
        },
        "totals": totals,
        "by_model": by_model_list,
        "token_coverage_pct": round(with_tokens / total_runs * 100, 1) if total_runs else 0.0,
    }


@router.get("/api/infra/dead-letter", response_model=InfraJobListResponse)
def infra_dead_letter(
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    namespace: str | None = Query(default=None),
    project_key: str | None = Query(default=None),
):
    """
    Jobs that **exhausted automatic retries** (``DEAD_LETTERED``): not claimable until
    ``POST .../retry`` or a new job is created. Sorted by ``updated_at`` descending.

    For operator-config / bad-input failures see ``FAILED_PERMANENT`` via ``GET /api/infra/jobs``.
    """
    from utils.luma_brain import list_jobs

    conn = _with_conn()
    try:
        items = list_jobs(
            conn,
            statuses=["DEAD_LETTERED"],
            namespace=namespace,
            project_key=project_key,
            limit=limit,
            offset=offset,
            sort="updated_at",
        )
        return {
            "count": len(items),
            "offset": offset,
            "limit": limit,
            "items": items,
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# RLHF: pairwise voting + Bradley-Terry reward model
# ---------------------------------------------------------------------------

class RLHFVoteRequest(BaseModel):
    winner_path: str = Field(..., description="Absolute file path of the preferred image")
    loser_path: str = Field(..., description="Absolute file path of the non-preferred image")
    session_key: str | None = Field(None, description="Optional session scope")
    voter_id: str | None = None


@router.post("/api/rlhf/vote")
def rlhf_submit_vote(body: RLHFVoteRequest, _ops: None = Depends(require_ops_auth)):
    """Record one pairwise human preference vote."""
    from pathlib import Path

    from utils.http_security import path_is_under_roots
    from utils.rlhf import record_vote

    if body.winner_path == body.loser_path:
        raise HTTPException(status_code=400, detail="winner_path and loser_path must differ")
    try:
        from services.gallery_runtime import gallery_path_roots

        roots = gallery_path_roots()
    except Exception:
        roots = []
    for label, raw in (("winner_path", body.winner_path), ("loser_path", body.loser_path)):
        try:
            p = Path(raw).expanduser().resolve(strict=False)
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"invalid {label}") from exc
        if not p.is_file() or (roots and not path_is_under_roots(p, roots)):
            raise HTTPException(status_code=403, detail=f"{label} not allowed")
    conn = _with_conn()
    try:
        vote_id = record_vote(
            conn,
            winner_path=str(Path(body.winner_path).expanduser().resolve()),
            loser_path=str(Path(body.loser_path).expanduser().resolve()),
            session_key=body.session_key,
            source="manual",
            voter_id=body.voter_id,
        )
        return {"ok": True, "vote_id": vote_id}
    finally:
        conn.close()


@router.get("/api/rlhf/pair")
def rlhf_get_pair(session_key: str | None = Query(None)):
    """Return a random image pair for the user to compare."""
    from utils.rlhf import get_candidate_pair, get_vote_count, load_catalog_image_paths

    fallback_paths: list[str] = []
    try:
        from services.gallery_runtime import runtime_base_dir

        fallback_paths = load_catalog_image_paths(
            os.path.join(runtime_base_dir(), "analysis_results.json")
        )
    except Exception:  # noqa: BLE001 - catalog is best-effort; voting still works without it
        fallback_paths = []

    conn = _with_conn()
    try:
        pair = get_candidate_pair(conn, session_key=session_key, fallback_paths=fallback_paths)
        total = get_vote_count(conn, session_key=session_key)
        return {"pair": list(pair) if pair else None, "total_votes": total}
    finally:
        conn.close()


@router.get("/api/rlhf/rankings")
def rlhf_rankings(
    session_key: str | None = Query(None),
    max_iter: int = Query(default=200, ge=10, le=2000),
):
    """
    Compute Bradley-Terry quality rankings for all images that have received
    at least one pairwise comparison vote.
    """
    from utils.rlhf import compute_bradley_terry, get_vote_count

    conn = _with_conn()
    try:
        rankings = compute_bradley_terry(conn, session_key=session_key, max_iter=max_iter)
        total_votes = get_vote_count(conn, session_key=session_key)
        return {
            "session_key": session_key,
            "total_votes": total_votes,
            "items": rankings,
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Prompt A/B experiment framework
# ---------------------------------------------------------------------------

class PromptVariantUpsertRequest(BaseModel):
    name: str
    prompt_text: str
    description: str = ""
    variant_tag: str = "control"
    config_json: str | None = None
    active: bool = True


class ExperimentRunRequest(BaseModel):
    variant_id: int
    experiment_name: str = "default"
    model_run_id: int | None = None
    image_path: str | None = None
    vlm_score: float | None = None
    outcome: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_ms: int | None = None


@router.get("/api/experiments/variants")
def experiments_list_variants(active_only: bool = Query(default=True)):
    """List registered prompt variants."""
    from utils.rlhf import list_prompt_variants

    conn = _with_conn()
    try:
        return {"variants": list_prompt_variants(conn, active_only=active_only)}
    finally:
        conn.close()


@router.post("/api/experiments/variants")
def experiments_upsert_variant(body: PromptVariantUpsertRequest, _ops: None = Depends(require_ops_auth)):
    """Register or update a prompt variant."""
    from utils.rlhf import upsert_prompt_variant

    conn = _with_conn()
    try:
        vid = upsert_prompt_variant(
            conn,
            name=body.name,
            prompt_text=body.prompt_text,
            description=body.description,
            variant_tag=body.variant_tag,
            config_json=body.config_json,
            active=body.active,
        )
        return {"ok": True, "variant_id": vid}
    finally:
        conn.close()


@router.post("/api/experiments/runs")
def experiments_record_run(body: ExperimentRunRequest, _ops: None = Depends(require_ops_auth)):
    """Record one prompt experiment run."""
    from utils.rlhf import record_experiment_run

    conn = _with_conn()
    try:
        run_id = record_experiment_run(
            conn,
            variant_id=body.variant_id,
            experiment_name=body.experiment_name,
            model_run_id=body.model_run_id,
            image_path=body.image_path,
            vlm_score=body.vlm_score,
            outcome=body.outcome,
            prompt_tokens=body.prompt_tokens,
            completion_tokens=body.completion_tokens,
            latency_ms=body.latency_ms,
        )
        return {"ok": True, "run_id": run_id}
    finally:
        conn.close()


@router.get("/api/experiments/results")
def experiments_results(
    experiment_name: str = Query(default="default"),
    window_hours: float = Query(default=168.0, ge=0.5, le=8760.0),
):
    """Per-variant aggregate stats: avg_score, win_rate_vs_control, token usage, latency."""
    import time
    from utils.rlhf import summarize_experiment

    since_ts = int(time.time() - window_hours * 3600)
    conn = _with_conn()
    try:
        summary = summarize_experiment(conn, experiment_name=experiment_name, since_ts=since_ts)
        return {
            "experiment_name": experiment_name,
            "window_hours": window_hours,
            "variants": summary,
        }
    finally:
        conn.close()
