"""Job/worker status vocabulary, documented transitions and namespace/project scope."""
from __future__ import annotations

import os
from typing import Any


class ClaimFenceError(ValueError):
    """Terminal write rejected: claim_generation / worker_id no longer owns the job row."""


# ``workers.status`` (see schema CHECK): control-plane + runtime. Only ``ONLINE`` may claim new
# work; ``DRAINING`` still runs in-flight work but takes no new claims; ``PAUSED`` / ``ERROR`` stop
# new claims. Heartbeat from workers must not clobber operator-set PAUSED/DRAINING/ERROR.
WORKER_STATUS_CONTROL_BLOCK_HEARTBEAT = frozenset({"PAUSED", "DRAINING", "ERROR"})


# Platform scope: one deployment may host many logical projects (SSOT: ``jobs`` columns; no per-worker scope in v1).
_DEFAULT_JOB_NAMESPACE = "default"
_DEFAULT_PROJECT_KEY = "default"


def _jobs_scope_sql_fragment(
    namespace: str | None,
    project_key: str | None,
    *,
    table_alias: str | None = None,
) -> tuple[str, list[Any]]:
    """Return a leading ``AND ...`` fragment and bound args for ``jobs`` scope filters."""
    pref = f"{table_alias}." if table_alias else ""
    parts: list[str] = []
    args: list[Any] = []
    if namespace is not None:
        parts.append(f"{pref}namespace = ?")
        args.append(_coalesce_job_scope(namespace, default=_DEFAULT_JOB_NAMESPACE))
    if project_key is not None:
        parts.append(f"{pref}project_key = ?")
        args.append(_coalesce_job_scope(project_key, default=_DEFAULT_PROJECT_KEY))
    if not parts:
        return "", []
    return " AND " + " AND ".join(parts), args


def dispatch_scope_from_env() -> tuple[str | None, str | None]:
    """
    Optional Celery dispatch filter from env (single deployment, multiple logical projects).

    - ``LIVEHOUSE_DISPATCH_NAMESPACE`` — when set (non-empty after trim), restrict runnable listing
      and provider dispatch signals to this namespace.
    - ``LIVEHOUSE_DISPATCH_PROJECT_KEY`` — same for project key (can combine with namespace).

    Empty or unset env → ``(None, None)`` (no filter; legacy behavior).
    """
    raw_ns = os.environ.get("LIVEHOUSE_DISPATCH_NAMESPACE")
    raw_pk = os.environ.get("LIVEHOUSE_DISPATCH_PROJECT_KEY")

    def _non_empty(raw: str | None) -> str | None:
        if raw is None:
            return None
        t = str(raw).strip()
        return t if t else None

    ns = _non_empty(raw_ns)
    pk = _non_empty(raw_pk)
    if ns is not None:
        ns = _coalesce_job_scope(ns, default=_DEFAULT_JOB_NAMESPACE)
    if pk is not None:
        pk = _coalesce_job_scope(pk, default=_DEFAULT_PROJECT_KEY)
    return ns, pk


def _coalesce_job_scope(value: str | None, *, default: str) -> str:
    t = (value if value is not None else default).strip()
    return t if t else default


_RUNNABLE_JOB_STATUSES = ("QUEUED", "FAILED_RETRYABLE")
_ACTIVE_JOB_STATUSES = ("CLAIMED", "PREPROCESSING", "INFERENCING", "POSTPROCESSING")


# ---------------------------------------------------------------------------
# SSOT ``jobs.status`` lifecycle (see also ``services.job_lifecycle`` orchestration helpers).
#
# Attempt / retry semantics (single consistent meaning across claim + fail_retryable):
#   - ``attempt`` increments **exactly once per successful claim** (QUEUED or FAILED_RETRYABLE → CLAIMED).
#   - ``max_attempts`` is the **maximum number of claims / executions**. After failing following the Nth claim,
#     if ``attempt >= max_attempts``, :func:`fail_job_retryable` promotes to DEAD_LETTERED instead of FAILED_RETRYABLE.
#   - Stuck requeue (:func:`requeue_stuck_jobs`) moves ACTIVE_PIPELINE → QUEUED **without**
#     incrementing ``attempt`` — it frees a phantom claim, not a failed execution retry.
#
# FAILED_RETRYABLE remains “open” until manual retry / success / cancel / exhaustion → DL.
# FAILED_PERMANENT is immediate terminal (see ``services.job_errors.classify_exception`` for routing hints).
# ---------------------------------------------------------------------------

JOB_STATUSES_RUNNABLE = frozenset({"QUEUED", "FAILED_RETRYABLE"})
JOB_STATUSES_ACTIVE_PIPELINE = frozenset({"CLAIMED", "PREPROCESSING", "INFERENCING", "POSTPROCESSING"})
JOB_STATUSES_TERMINAL = frozenset({"SUCCEEDED", "FAILED_PERMANENT", "DEAD_LETTERED", "CANCELLED"})


# FAILED_RETRYABLE is terminal for *the current enqueue/claim burst* but may return to runnable via reclaim.
JOB_STATUSES_FAILED_OPEN = frozenset({"FAILED_RETRYABLE"})
JOB_STATUSES_MANUAL_RETRY_ALLOWED_FROM = frozenset(
    {
        "DEAD_LETTERED",
        "FAILED_PERMANENT",
        "FAILED_RETRYABLE",
        "SUCCEEDED",
        "CANCELLED",
    }
)
DOCUMENTED_PIPELINE_FORWARD_EDGES = frozenset(
    {
        ("CLAIMED", "PREPROCESSING"),
        ("PREPROCESSING", "INFERENCING"),
        ("INFERENCING", "POSTPROCESSING"),
        ("POSTPROCESSING", "SUCCEEDED"),
        # ANALYZE_* path skips POSTPROCESSING and succeeds straight from inferencing today.
        ("INFERENCING", "SUCCEEDED"),
    }
)
DOCUMENTED_MAINTENANCE_EDGES = frozenset(
    {
        ("QUEUED", "CLAIMED"),
        ("FAILED_RETRYABLE", "CLAIMED"),
        ("FAILED_RETRYABLE", "DEAD_LETTERED"),  # reconcile_exhausted_retryable_to_dead_letter + exhaustion in fail_retryable
        # Stuck recovery: any active slot back to the dispatch queue.
        ("CLAIMED", "QUEUED"),
        ("PREPROCESSING", "QUEUED"),
        ("INFERENCING", "QUEUED"),
        ("POSTPROCESSING", "QUEUED"),
        # Operator actions.
        ("QUEUED", "CANCELLED"),
        ("CLAIMED", "CANCELLED"),
        ("PREPROCESSING", "CANCELLED"),
        ("INFERENCING", "CANCELLED"),
        ("POSTPROCESSING", "CANCELLED"),
        ("FAILED_RETRYABLE", "CANCELLED"),
        # manual_retry_job
        ("DEAD_LETTERED", "QUEUED"),
        ("FAILED_PERMANENT", "QUEUED"),
        ("FAILED_RETRYABLE", "QUEUED"),
        ("SUCCEEDED", "QUEUED"),
        ("CANCELLED", "QUEUED"),
    }
)


def job_transition_is_documented_ssot(from_status: str | None, to_status: str | None) -> bool:
    """
    Whether ``(from_status, to_status)`` matches a **documented** transition produced by this module’s helpers.

    Not exhaustive of every historical row in ``job_events`` (``update_job_status`` does not hard-enforce guards),
    but covers claim / pipeline forwards / cancellations / stuck requeue / retry / exhaustion paths.

    Operators may use manual SQL or drift older DBs — treat False as “review”, not necessarily “illegal”.
    """
    fs = str(from_status or "").strip()
    ts = str(to_status or "").strip()
    if not fs or not ts:
        return False
    pair = (fs, ts)
    if pair in DOCUMENTED_PIPELINE_FORWARD_EDGES or pair in DOCUMENTED_MAINTENANCE_EDGES:
        return True
    # Fail / succeed shortcuts from arbitrary pipeline depth (executor records failure from current stage).
    if fs in JOB_STATUSES_ACTIVE_PIPELINE and ts in (
        "SUCCEEDED",
        "FAILED_RETRYABLE",
        "FAILED_PERMANENT",
        "DEAD_LETTERED",
    ):
        return True
    return False


# ``PIPELINE_STAGE`` jobs may be QUEUED but unclaimable until ``depends_on_job_id`` is SUCCEEDED.
def _sql_dependency_satisfied() -> str:
    return (
        "(jobs.depends_on_job_id IS NULL OR "
        "(SELECT d.status FROM jobs d WHERE d.id = jobs.depends_on_job_id) = 'SUCCEEDED')"
    )


def _status_placeholders(values: tuple[str, ...]) -> str:
    return ",".join("?" for _ in values)
