"""``model_runs`` / attempt ledger: one row per inference, plus cost roll-ups."""
from __future__ import annotations

import hashlib
import logging
import sqlite3
import threading
import time
from typing import Any



def inference_request_payload_hash(
    *,
    prompt: str,
    image_path: str,
    model_name: str | None = None,
) -> str:
    """SHA-256 hex digest for audit/dedup (prompt + image path + model hint)."""
    raw = f"{model_name or ''}\x00{prompt}\x00{image_path}"
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()


def create_model_run_and_mark_started(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    provider: str,
    model_name: str | None = None,
    request_payload_hash: str | None = None,
    primary_provider: str | None = None,
    fallback_provider: str | None = None,
    primary_model: str | None = None,
    prompt_length: int | None = None,
    queue_wait_ms: int | None = None,
) -> int:
    """Insert ``model_runs`` as ``QUEUED`` then ``STARTED`` in **one** transaction; returns ``id``.

    Avoids a window where another process only sees ``QUEUED`` without ``STARTED``, and keeps
    parent ``jobs`` visibility consistent under ``BEGIN IMMEDIATE``.
    """
    now = int(time.time())
    pp = (primary_provider or provider or "").strip() or None
    fb = (fallback_provider or "").strip() or None
    pm = (primary_model or model_name or "").strip() or None
    _log = logging.getLogger(__name__)
    conn.execute("BEGIN IMMEDIATE")
    try:
        _log.debug(
            "luma_brain tx begin create_model_run_and_mark_started job_id=%s thread=%s",
            int(job_id),
            threading.current_thread().name,
        )
        hit = conn.execute("SELECT 1 FROM jobs WHERE id = ?", (int(job_id),)).fetchone()
        if hit is None:
            raise ValueError(
                f"Cannot create model_run: jobs.id={int(job_id)} does not exist "
                "(foreign key target missing; wrong id, wrong LUMA_BRAIN_DB, or uncommitted job row)"
            )
        cur = conn.execute(
            """
            INSERT INTO model_runs (
                job_id, provider, model_name, primary_provider, fallback_provider, primary_model,
                request_payload_hash, status, degraded, fallback_used, prompt_length, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 'QUEUED', 0, 0, ?, ?)
            """,
            (job_id, provider, model_name, pp, fb, pm, request_payload_hash, prompt_length, now),
        )
        rid = int(cur.lastrowid)
        if queue_wait_ms is not None:
            conn.execute(
                """
                UPDATE model_runs
                SET status = 'STARTED',
                    queue_wait_ms = ?
                WHERE id = ?
                """,
                (max(0, int(queue_wait_ms)), rid),
            )
        else:
            conn.execute(
                "UPDATE model_runs SET status = 'STARTED' WHERE id = ?",
                (rid,),
            )
        conn.commit()
        _log.debug(
            "luma_brain tx committed create_model_run_and_mark_started run_id=%s job_id=%s",
            rid,
            int(job_id),
        )
        return rid
    except Exception:
        conn.rollback()
        _log.debug(
            "luma_brain tx rollback create_model_run_and_mark_started job_id=%s",
            int(job_id),
        )
        raise


def mark_model_run_succeeded(
    conn: sqlite3.Connection,
    *,
    run_id: int,
    latency_ms: int,
    degraded: int = 0,
    model_name: str | None = None,
    # Extended ledger (optional; all no-op if omitted by older callers)
    end_to_end_latency_ms: int | None = None,
    provider_latency_ms: int | None = None,
    final_model: str | None = None,
    primary_provider: str | None = None,
    fallback_provider: str | None = None,
    primary_model: str | None = None,
    fallback_used: int = 0,
    response_length: int | None = None,
    outcome_attribution: str | None = None,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    total_tokens: int | None = None,
) -> None:
    """
    Mark ``SUCCEEDED``.

    ``latency_ms`` and ``end_to_end_latency_ms`` both store E2E wall time (queue worker ``infer()``) for
    backward compatibility; ``provider_latency_ms`` is the sum of primary (+ optional fallback) hops.
    ``*_tokens`` are best-effort provider usage counts (NULL when the backend does not report them);
    ``total_tokens`` defaults to ``prompt + completion`` when only the two parts are given.
    """
    e2e = end_to_end_latency_ms if end_to_end_latency_ms is not None else latency_ms
    prov_ms = provider_latency_ms if provider_latency_ms is not None else e2e
    pt = int(prompt_tokens) if prompt_tokens is not None else None
    ct = int(completion_tokens) if completion_tokens is not None else None
    tt = int(total_tokens) if total_tokens is not None else None
    if tt is None and (pt is not None or ct is not None):
        tt = (pt or 0) + (ct or 0)
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            """
            UPDATE model_runs
            SET status = 'SUCCEEDED',
                latency_ms = ?,
                end_to_end_latency_ms = ?,
                provider_latency_ms = ?,
                degraded = ?,
                fallback_used = ?,
                model_name = COALESCE(?, model_name),
                final_model = COALESCE(?, final_model),
                primary_provider = COALESCE(?, primary_provider),
                fallback_provider = COALESCE(?, fallback_provider),
                primary_model = COALESCE(?, primary_model),
                response_length = COALESCE(?, response_length),
                prompt_tokens = COALESCE(?, prompt_tokens),
                completion_tokens = COALESCE(?, completion_tokens),
                total_tokens = COALESCE(?, total_tokens),
                outcome_attribution = COALESCE(?, outcome_attribution)
            WHERE id = ?
            """,
            (
                max(0, int(latency_ms)),
                max(0, int(e2e)),
                max(0, int(prov_ms)),
                1 if degraded else 0,
                1 if fallback_used else 0,
                model_name,
                final_model,
                primary_provider,
                fallback_provider,
                primary_model,
                response_length,
                pt,
                ct,
                tt,
                outcome_attribution,
                run_id,
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def mark_model_run_failed(
    conn: sqlite3.Connection,
    *,
    run_id: int,
    latency_ms: int | None = None,
    error_message: str | None = None,
    degraded: int = 0,
    model_name: str | None = None,
    status: str = "FAILED",
    end_to_end_latency_ms: int | None = None,
    provider_latency_ms: int | None = None,
    final_model: str | None = None,
    error_type: str | None = None,
    primary_provider: str | None = None,
    fallback_provider: str | None = None,
    primary_model: str | None = None,
    fallback_used: int = 0,
    response_length: int | None = None,
    outcome_attribution: str | None = None,
) -> None:
    """Mark terminal failure (``FAILED``, ``TIMEOUT``, or ``CANCELLED``)."""
    if status not in ("FAILED", "TIMEOUT", "CANCELLED"):
        raise ValueError(f"invalid model_run terminal status: {status}")
    msg = (error_message or "")[:2000] if error_message else None
    e2e = end_to_end_latency_ms if end_to_end_latency_ms is not None else latency_ms
    prov_ms = (
        int(provider_latency_ms) if provider_latency_ms is not None else (int(e2e) if e2e is not None else None)
    )
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            """
            UPDATE model_runs
            SET status = ?,
                latency_ms = ?,
                end_to_end_latency_ms = ?,
                provider_latency_ms = ?,
                degraded = ?,
                fallback_used = ?,
                error_message = ?,
                error_type = ?,
                model_name = COALESCE(?, model_name),
                final_model = COALESCE(?, final_model),
                primary_provider = COALESCE(?, primary_provider),
                fallback_provider = COALESCE(?, fallback_provider),
                primary_model = COALESCE(?, primary_model),
                response_length = COALESCE(?, response_length),
                outcome_attribution = COALESCE(?, outcome_attribution)
            WHERE id = ?
            """,
            (
                status,
                max(0, int(latency_ms)) if latency_ms is not None else None,
                max(0, int(e2e)) if e2e is not None else None,
                max(0, int(prov_ms)) if prov_ms is not None else None,
                1 if degraded else 0,
                1 if fallback_used else 0,
                msg,
                error_type,
                model_name,
                final_model,
                primary_provider,
                fallback_provider,
                primary_model,
                response_length,
                outcome_attribution,
                run_id,
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def replace_model_run_attempts(
    conn: sqlite3.Connection,
    *,
    model_run_id: int,
    attempts: list[dict[str, Any]],
) -> None:
    """Replace all attempt rows for a model run (ordered ``seq`` = list index)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("DELETE FROM model_run_attempts WHERE model_run_id = ?", (int(model_run_id),))
        for i, a in enumerate(attempts):
            conn.execute(
                """
                INSERT INTO model_run_attempts (
                    model_run_id, seq, role, provider_id, model_name, latency_ms,
                    ok, error_type, error_message, primary_skipped, endpoint, fallback_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(model_run_id),
                    i,
                    str(a.get("role") or "primary"),
                    str(a.get("provider_id") or "unknown"),
                    a.get("model_name"),
                    max(0, int(a.get("latency_ms") or 0)),
                    1 if a.get("ok") else 0,
                    a.get("error_type"),
                    (str(a.get("error_message") or ""))[:2000] or None,
                    1 if a.get("primary_skipped") else 0,
                    (str(a.get("endpoint") or ""))[:500] or None,
                    (str(a.get("fallback_reason") or ""))[:120] or None,
                ),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def list_model_run_attempts_for_runs(
    conn: sqlite3.Connection,
    *,
    run_ids: list[int],
) -> dict[int, list[dict[str, Any]]]:
    """Map ``model_run_id`` → ordered attempt dicts (booleans normalized for JSON)."""
    if not run_ids:
        return {}
    cap_ids = [int(x) for x in run_ids]
    qm = ",".join("?" * len(cap_ids))
    rows = conn.execute(
        f"""
        SELECT id, model_run_id, seq, role, provider_id, model_name, latency_ms,
               ok, error_type, error_message, primary_skipped, endpoint,
               fallback_reason, created_at
        FROM model_run_attempts
        WHERE model_run_id IN ({qm})
        ORDER BY model_run_id ASC, seq ASC
        """,
        cap_ids,
    ).fetchall()
    out: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        d = dict(r)
        rid = int(d.pop("model_run_id"))
        d["ok"] = bool(d.get("ok"))
        d["primary_skipped"] = bool(d.get("primary_skipped"))
        out.setdefault(rid, []).append(d)
    return out


def list_model_runs_for_job(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Return recent ``model_runs`` rows for a job (newest first)."""
    cap = max(1, min(1000, int(limit)))
    rows = conn.execute(
        """
        SELECT * FROM model_runs
        WHERE job_id = ?
        ORDER BY id DESC
        LIMIT ?
        """,
        (int(job_id), cap),
    ).fetchall()
    return [dict(r) for r in rows]


def _percentile_int(sorted_values: list[int], p: float) -> int:
    """Nearest-rank percentile over a pre-sorted list (0 when empty)."""
    if not sorted_values:
        return 0
    if len(sorted_values) == 1:
        return int(sorted_values[0])
    k = max(0, min(len(sorted_values) - 1, int(round((p / 100.0) * (len(sorted_values) - 1)))))
    return int(sorted_values[k])


def summarize_model_run_costs(
    conn: sqlite3.Connection,
    *,
    since_ts: int | None = None,
    input_usd_per_mtok: float = 0.0,
    output_usd_per_mtok: float = 0.0,
    group_by_model: bool = False,
) -> list[dict[str, Any]]:
    """
    Aggregate token usage / latency / cost across ``model_runs`` for cost-per-inference reporting.

    Cost is derived (not stored per row) from token counts and the supplied per-million-token prices,
    so re-pricing never requires a backfill. Returns one ``{"final_model"?, runs, succeeded, tokens,
    avg/p95 latency, est cost}`` summary row (or one per ``final_model`` when ``group_by_model``).
    Rows with NULL token columns contribute to counts/latency but not to token/cost sums.
    """
    where = "status = 'SUCCEEDED'"
    params: list[Any] = []
    if since_ts is not None:
        where += " AND created_at >= ?"
        params.append(int(since_ts))

    in_price = max(0.0, float(input_usd_per_mtok))
    out_price = max(0.0, float(output_usd_per_mtok))

    def _summarize(label: str | None, run_rows: list[sqlite3.Row]) -> dict[str, Any]:
        n = len(run_rows)
        lat = sorted(int(r["end_to_end_latency_ms"] or 0) for r in run_rows)
        prompt_tok = sum(int(r["prompt_tokens"] or 0) for r in run_rows)
        completion_tok = sum(int(r["completion_tokens"] or 0) for r in run_rows)
        with_tokens = sum(1 for r in run_rows if r["total_tokens"] is not None)
        cost = (prompt_tok / 1_000_000.0) * in_price + (completion_tok / 1_000_000.0) * out_price
        out: dict[str, Any] = {
            "runs": n,
            "runs_with_token_usage": with_tokens,
            "prompt_tokens": prompt_tok,
            "completion_tokens": completion_tok,
            "total_tokens": prompt_tok + completion_tok,
            "avg_latency_ms": int(sum(lat) / n) if n else 0,
            "p95_latency_ms": _percentile_int(lat, 95),
            "est_cost_usd": round(cost, 6),
            "est_cost_per_1k_usd": round((cost / n) * 1000.0, 6) if n else 0.0,
            "avg_completion_tokens": round(completion_tok / with_tokens, 1) if with_tokens else 0.0,
        }
        if label is not None:
            out = {"final_model": label, **out}
        return out

    if group_by_model:
        rows = conn.execute(
            f"SELECT * FROM model_runs WHERE {where} ORDER BY final_model ASC, id ASC",
            params,
        ).fetchall()
        buckets: dict[str, list[sqlite3.Row]] = {}
        for r in rows:
            buckets.setdefault(str(r["final_model"] or r["model_name"] or "unknown"), []).append(r)
        return [_summarize(model, rs) for model, rs in sorted(buckets.items())]

    rows = conn.execute(f"SELECT * FROM model_runs WHERE {where}", params).fetchall()
    return [_summarize(None, rows)]
