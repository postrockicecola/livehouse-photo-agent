"""SQLite luma_brain ledger helpers (shared by gallery_server and Celery).

**Execution SSOT:** ``jobs.status`` + ``job_events`` (claim, stages, retries, terminal outcomes).
Celery task state is not authoritative. Canonical status sets / documented edges live in ``states`` under
``JOB_STATUSES_*``, ``DOCUMENTED_*_EDGES``, and ``job_transition_is_documented_ssot``.

**Photos ledger:** ``photos.status`` carries ingest progress and per-file analysis *outcome* only
(``NEW`` → ``INGESTED`` → ``ANALYZED``). It must not gate executor admission or in-flight work;
``ANALYZING`` on photos is legacy cleanup only. Job seeding may still *discover* candidate sessions
via ``photos.status = 'INGESTED'`` (work not yet marked analyzed), which is outcome bookkeeping —
not a second state machine for running jobs.

Platform scope: ``jobs.namespace`` and ``jobs.project_key`` (default ``default``) partition work for
multi-product *labeling* without auth. Filter via :func:`list_jobs`, Celery dispatch env
(see :func:`dispatch_scope_from_env`), and ``GET /api/infra/metrics`` /
``GET /api/infra/jobs`` query params; see ``docs/PLATFORM_SCOPE.txt`` and ``luma_brain_schema.sql``.

Layout (import from ``utils.luma_brain``; submodules are an implementation detail):

- ``db`` — database location, schema bootstrap, additive migrations and connections.
- ``states`` — job/worker status vocabulary, documented transitions and namespace/project scope.
- ``jobs`` — create, seed, query and annotate ``jobs`` / ``job_events`` rows.
- ``transitions`` — claim jobs and move them through their lifecycle, fenced by claim generation.
- ``recovery`` — requeue, dead-letter and manually retry jobs whose execution was lost.
- ``workers`` — worker registry, heartbeats, admission and dispatch headroom.
- ``model_runs`` — ``model_runs`` / attempt ledger: one row per inference, plus cost roll-ups.
- ``artifacts`` — ``artifacts`` rows derived from job success events.
- ``telemetry`` — dashboard roll-ups, runtime snapshots and infra metric samples.
"""
# ruff: noqa: F401 — this package re-exports its public surface.
from __future__ import annotations

from utils.luma_brain.artifacts import (
    enrich_job_with_success_artifacts,
    list_artifacts_for_job,
    sync_job_artifacts_from_success_event,
)
from utils.luma_brain.db import (
    brain_connect,
    brain_db_path,
    coerce_positive_job_id,
)
from utils.luma_brain.jobs import (
    analyze_path_job_payload,
    append_job_event,
    create_analyze_path_job,
    create_job,
    finalize_analyzed,
    get_job,
    get_jobs_dispatch_metadata,
    list_job_ids_by_trace_id,
    list_jobs,
    list_jobs_for_stage_group,
    list_runnable_analyze_jobs_for_ingested_sessions,
    list_runnable_job_ids_for_dispatch,
    patch_job_payload,
    seed_analyze_session_jobs,
)
from utils.luma_brain.model_runs import (
    create_model_run_and_mark_started,
    inference_request_payload_hash,
    list_model_run_attempts_for_runs,
    list_model_runs_for_job,
    mark_model_run_failed,
    mark_model_run_succeeded,
    replace_model_run_attempts,
    summarize_model_run_costs,
)
from utils.luma_brain.recovery import (
    manual_retry_job,
    reconcile_exhausted_retryable_to_dead_letter,
    release_orphaned_claims_for_worker,
    requeue_stuck_jobs,
)
from utils.luma_brain.states import (
    ClaimFenceError,
    DOCUMENTED_MAINTENANCE_EDGES,
    DOCUMENTED_PIPELINE_FORWARD_EDGES,
    JOB_STATUSES_ACTIVE_PIPELINE,
    JOB_STATUSES_FAILED_OPEN,
    JOB_STATUSES_MANUAL_RETRY_ALLOWED_FROM,
    JOB_STATUSES_RUNNABLE,
    JOB_STATUSES_TERMINAL,
    WORKER_STATUS_CONTROL_BLOCK_HEARTBEAT,
    _DEFAULT_JOB_NAMESPACE,
    _DEFAULT_PROJECT_KEY,
    _coalesce_job_scope,
    _jobs_scope_sql_fragment,
    dispatch_scope_from_env,
    job_transition_is_documented_ssot,
)
from utils.luma_brain.telemetry import (
    collect_brain_dashboard,
    gather_provider_dispatch_signals,
    list_infra_metric_samples,
    list_infra_runtime_snapshots,
    record_infra_metric_sample,
    upsert_infra_runtime_snapshot,
)
from utils.luma_brain.transitions import (
    assert_active_claim,
    claim_jobs,
    fail_job_dead_lettered,
    fail_job_permanent,
    fail_job_retryable,
    mark_job_succeeded,
    update_job_status,
)
from utils.luma_brain.workers import (
    cluster_headroom_for_dispatch,
    count_active_jobs_for_worker,
    executor_pool_headroom_for_dispatch,
    heartbeat_worker,
    mark_stale_workers_offline,
    register_or_update_worker,
    set_worker_control_status,
    worker_executor_claim_gate_for_job,
    worker_runtime_admission,
)
