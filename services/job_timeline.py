"""Read models for the infra console: one job's timeline and its stage-group graph."""
from __future__ import annotations

import json
from typing import Any, Mapping

from utils.luma_brain import (
    _DEFAULT_JOB_NAMESPACE,
    _DEFAULT_PROJECT_KEY,
    enrich_job_with_success_artifacts,
    get_job,
    list_job_ids_by_trace_id,
    list_jobs_for_stage_group,
    list_model_run_attempts_for_runs,
    list_model_runs_for_job,
)

FAILED_STATUSES = frozenset({"FAILED_PERMANENT", "FAILED_RETRYABLE", "DEAD_LETTERED", "CANCELLED"})

_SPAN_ORDER = {"job_event": 0, "model_run": 1, "inference_attempt": 2, "artifact": 3}
_CONTEXT_KEYS = (
    "queue_wait_ms", "preprocess_ms", "inference_ms", "postprocess_ms", "total_latency_ms",
    "namespace", "project_key", "error_code",
)
_MODEL_RUN_META_KEYS = (
    "status", "provider", "model_name", "primary_provider", "fallback_used", "degraded",
    "error_type", "error_message", "outcome_attribution",
)
_ATTEMPT_META_KEYS = (
    "seq", "role", "provider_id", "model_name", "ok", "latency_ms", "error_type", "error_message",
    "primary_skipped",
)
_ARTIFACT_META_KEYS = ("path", "taxonomy", "role", "is_primary", "artifact_id", "stage", "source", "job_event_id")


def project_scope(job: Mapping[str, Any]) -> dict[str, str]:
    return {
        "namespace": str(job.get("namespace") or _DEFAULT_JOB_NAMESPACE),
        "project_key": str(job.get("project_key") or _DEFAULT_PROJECT_KEY),
    }


def with_attempts(conn: Any, runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Model runs, each carrying its provider ``attempts``."""
    if not runs:
        return runs
    by_run = list_model_run_attempts_for_runs(conn, run_ids=[int(r["id"]) for r in runs])
    return [{**r, "attempts": list(by_run.get(int(r["id"]), []))} for r in runs]


def build_job_timeline(conn: Any, *, job_id: int) -> dict[str, Any] | None:
    """Job, events, model runs, worker, artifacts and one sorted ``spans`` list; ``None`` if unknown."""
    job = get_job(conn, job_id=job_id)
    if job is None:
        return None
    job = enrich_job_with_success_artifacts(conn, job)
    scope = {"scope_namespace": job.get("namespace"), "scope_project_key": job.get("project_key")}

    events = [
        dict(r)
        for r in conn.execute(
            """
            SELECT id, job_id, from_status, to_status, created_at, message, payload_json
            FROM job_events
            WHERE job_id = ?
            ORDER BY created_at ASC, id ASC
            LIMIT 2000
            """,
            (job_id,),
        )
    ]
    newest_first = list_model_runs_for_job(conn, job_id=job_id, limit=200)
    model_runs = [{**r, **scope} for r in with_attempts(conn, newest_first[::-1])]
    artifacts = [a for a in job.get("output_artifacts") or [] if isinstance(a, dict)]
    primary = job.get("primary_artifact")
    trace_id = str(job.get("trace_id") or "").strip() or None

    spans = [
        *(_event_span(e) for e in events),
        *(span for run in model_runs for span in _model_run_spans(run, scope)),
        *_artifact_spans(job, artifacts, events),
    ]
    spans.sort(key=lambda s: (s["ts"], _SPAN_ORDER[s["kind"]], s["id"]))

    root_job_id = int(job["root_job_id"] if job.get("root_job_id") is not None else job_id)
    group = list_jobs_for_stage_group(conn, root_job_id=root_job_id)
    return {
        "job": job,
        "project_scope": project_scope(job),
        "trace_id": trace_id,
        "related_job_ids": list_job_ids_by_trace_id(conn, trace_id=trace_id) if trace_id else [int(job_id)],
        "events": events,
        "model_runs": model_runs,
        "artifacts": artifacts,
        "primary_artifact": primary if isinstance(primary, dict) else None,
        "worker": _worker(conn, job.get("worker_id")),
        "context": _context(job),
        "spans": spans,
        "time_window": _time_window(spans, default=int(job.get("created_at") or 0)),
        "job_relationships": _relationships(job, group),
        "job_graph": build_stage_job_graph(job, group, root_job_id=root_job_id),
    }


def _worker(conn: Any, worker_id: Any) -> dict[str, Any] | None:
    if worker_id is None:
        return None
    row = conn.execute(
        """
        SELECT id, worker_name, worker_type, status, last_heartbeat, capacity, inflight, created_at, updated_at
        FROM workers
        WHERE id = ?
        """,
        (int(worker_id),),
    ).fetchone()
    return dict(row) if row is not None else None


def _context(job: Mapping[str, Any]) -> dict[str, Any]:
    """Queue, latency and router hints stored on the job row."""
    payload = job.get("payload_json") or {}
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError:
            payload = {}
    lineage = job.get("artifact_lineage")
    return {
        **{k: job.get(k) for k in _CONTEXT_KEYS},
        "job_provider": job.get("provider"),
        "job_model": job.get("model_name"),
        "error_message": str(job.get("error_message") or "")[:500] or None,
        "payload_json_preview": payload if isinstance(payload, dict) and len(payload) <= 32 else {},
        "artifact_lineage": lineage if isinstance(lineage, dict) else None,
    }


# --- spans ------------------------------------------------------------------------


def _span(span_id: str, kind: str, ts: Any, label: str, meta: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "id": span_id,
        "kind": kind,
        "ts": int(ts or 0),
        "label": label[:200],
        "from_status": None,
        "to_status": None,
        "duration_ms": None,
        "queue_wait_ms": None,
        "meta": meta,
        **extra,
    }


def _event_span(event: Mapping[str, Any]) -> dict[str, Any]:
    before, after = event.get("from_status"), event.get("to_status")
    return _span(
        f"je-{event['id']}",
        "job_event",
        event["created_at"],
        str(event.get("message") or f"{before or '∅'} → {after or '∅'}"),
        {"event_id": event["id"]},
        from_status=before,
        to_status=after,
    )


def _model_run_spans(run: Mapping[str, Any], scope: Mapping[str, Any]) -> list[dict[str, Any]]:
    run_id = int(run["id"])
    provider = run.get("primary_provider") or run.get("provider") or "?"
    model = run.get("final_model") or run.get("primary_model") or run.get("model_name") or "?"
    latencies = (run.get(k) for k in ("end_to_end_latency_ms", "latency_ms", "provider_latency_ms"))
    duration = next((max(0, int(v)) for v in latencies if v is not None), None)
    attempts = run.get("attempts") or []
    meta = {**{k: run[k] for k in _MODEL_RUN_META_KEYS if k in run}, **scope}
    if attempts:
        meta["attempts"] = attempts
    spans = [
        _span(
            f"mr-{run_id}",
            "model_run",
            run.get("created_at"),
            f"Inference {run_id} · {run.get('status') or ''} · {provider}/{model}",
            meta,
            duration_ms=duration,
            queue_wait_ms=run.get("queue_wait_ms"),
        )
    ]
    for attempt in attempts:
        seq = attempt.get("seq")
        spans.append(
            _span(
                f"mr-{run_id}-att-{seq if seq is not None else 'x'}",
                "inference_attempt",
                run.get("created_at"),
                f"Infer #{seq} · {attempt.get('role') or '?'} · {'ok' if attempt.get('ok') else 'fail'} · "
                f"{attempt.get('provider_id') or '?'}/{attempt.get('model_name') or ''}",
                {k: attempt.get(k) for k in _ATTEMPT_META_KEYS if attempt.get(k) is not None or k == "ok"},
                duration_ms=attempt.get("latency_ms"),
            )
        )
    return spans


def _artifact_spans(
    job: Mapping[str, Any], artifacts: list[dict[str, Any]], events: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    succeeded_at = {int(e["id"]): e["created_at"] for e in events if e.get("to_status") == "SUCCEEDED"}
    spans = []
    for i, artifact in enumerate(artifacts):
        kind = str(artifact.get("kind") or "artifact")
        artifact_id = artifact.get("artifact_id")
        details = artifact.get("metadata") if isinstance(artifact.get("metadata"), dict) else artifact
        meta = {**{k: artifact.get(k) for k in _ARTIFACT_META_KEYS}, "kind": kind, "category": details.get("category")}
        event_id = artifact.get("job_event_id")
        if event_id is not None and int(event_id) in succeeded_at:
            meta["ledger_link"] = "succeeded_job_event"
            meta["ledger_event_created_at"] = int(succeeded_at[int(event_id)] or 0)
        generated_at = artifact.get("generated_at")
        spans.append(
            _span(
                f"art-{artifact_id if artifact_id is not None else i}",
                "artifact",
                generated_at if generated_at is not None else job.get("updated_at"),
                kind,
                {k: v for k, v in meta.items() if v is not None},
            )
        )
    return spans


def _time_window(spans: list[dict[str, Any]], *, default: int) -> dict[str, int]:
    edges = [s["ts"] + (s["duration_ms"] or 0) * k // 1000 for s in spans if s["ts"] for k in (0, 1)] or [default]
    start = min(edges)
    end = max(max(edges), start + 1)
    return {"t0": start, "t1": end, "width_seconds": end - start}


# --- stage group ------------------------------------------------------------------


def _optional_int(value: Any) -> int | None:
    return int(value) if value is not None else None


def _relationships(job: Mapping[str, Any], group: list[dict[str, Any]]) -> dict[str, Any]:
    job_id = int(job["id"])
    root = _optional_int(job.get("root_job_id"))
    return {
        "root_job_id": job_id if root is None else root,
        "parent_job_id": _optional_int(job.get("parent_job_id")),
        "depends_on_job_id": _optional_int(job.get("depends_on_job_id")),
        "child_job_ids": sorted(int(r["id"]) for r in group if r.get("parent_job_id") == job_id),
        "dependent_job_ids": sorted(int(r["id"]) for r in group if r.get("depends_on_job_id") == job_id),
        "is_root_of_group": root is None or root == job_id,
    }


def build_stage_job_graph(
    job: Mapping[str, Any], group: list[dict[str, Any]], *, root_job_id: int
) -> dict[str, Any]:
    """
    ``depends_on_job_id`` graph of one stage group, with its critical path by job latency.

    A job depends on at most one other, so every path is the chain of its producers.
    """
    rows = {int(r["id"]): r for r in group}
    latency = {i: max(0, int(r.get("total_latency_ms") or 0)) for i, r in rows.items()}

    def producer(job_id: int) -> int | None:
        dep = _optional_int(rows[job_id].get("depends_on_job_id"))
        return dep if dep in rows else None

    def chain(job_id: int) -> list[int]:
        """``job_id`` and everything it waits for, nearest first; stops if the chain loops."""
        out: list[int] = []
        current: int | None = job_id
        while current is not None and current not in out:
            out.append(current)
            current = producer(current)
        return out

    chains = {i: chain(i) for i in sorted(rows)}
    acyclic = all(producer(c[-1]) is None for c in chains.values())
    failed = [i for i in chains if str(rows[i].get("status") or "") in FAILED_STATUSES]

    critical: dict[str, Any] | None = None
    bottleneck: dict[str, Any] | None = None
    on_path: set[int] = set()
    if chains and acyclic:
        longest = max(chains.values(), key=lambda c: sum(latency[i] for i in c))
        path, total = longest[::-1], sum(latency[i] for i in longest)
        slowest = max(path, key=lambda i: latency[i])
        on_path = set(path)
        critical = {
            "job_ids": path,
            "total_ms": total,
            "method": "weighted_longest_path_depends_on_dag",
            "note": "latency per node summed on the longest-weight path (not wall-clock overlap)",
        }
        bottleneck = {
            "job_id": slowest,
            "total_latency_ms": latency[slowest],
            "share_of_critical_path": latency[slowest] / total if total else None,
        }
    elif chains:
        critical = {
            "job_ids": [],
            "total_ms": None,
            "method": None,
            "note": "cycle_or_missing_toposort — graph may have a cycle or inconsistent depends_on",
        }

    nodes = [_graph_node(r) for r in rows.values()]
    if acyclic:
        for node in nodes:
            node["on_critical_path"] = node["job_id"] in on_path
    edges: list[dict[str, Any]] = []
    for i, row in rows.items():
        dep = producer(i)
        if dep is not None:
            aligned = {"aligned_parent": True} if row.get("parent_job_id") == dep else {}
            edges.append({"from_job_id": dep, "to_job_id": i, "kind": "depends_on", **aligned})

    impact = []
    for i in failed:
        blocked = sorted((j for j, c in chains.items() if j != i and i in c), key=lambda j: len(chains[j]))
        impact.append(
            {
                "failed_job_id": i,
                "status": rows[i]["status"],
                "blocks_downstream_job_ids": blocked,
                "downstream_count": len(blocked),
            }
        )
    return {
        "scope": "stage_group",
        "root_job_id": root_job_id,
        "anchor_job_id": int(job["id"]),
        "nodes": nodes,
        "edges": edges,
        "stage_dag": {
            "node_count": len(nodes),
            "edges": [{"from": e["from_job_id"], "to": e["to_job_id"]} for e in edges],
        },
        "critical_path": critical,
        "bottleneck": bottleneck,
        "failure_impact": impact,
    }


def _graph_node(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "job_id": int(row["id"]),
        **{k: row.get(k) for k in ("job_type", "stage_name", "stage_order", "status", "total_latency_ms")},
        **{k: _optional_int(row.get(k)) for k in ("root_job_id", "parent_job_id", "depends_on_job_id")},
        "is_terminal_failure": str(row.get("status") or "") in FAILED_STATUSES,
    }
