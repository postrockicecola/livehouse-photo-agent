"""``artifacts`` rows derived from job success events."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any


def _sha256_file(path: str, *, max_bytes: int = 64 * 1024 * 1024) -> str | None:
    """Best-effort content digest for local artifact files (skip missing/huge)."""
    try:
        p = Path(path)
        if not p.is_file():
            return None
        size = int(p.stat().st_size)
        if size <= 0 or size > max_bytes:
            return None
        h = hashlib.sha256()
        with p.open("rb") as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _artifact_row_to_public(row: sqlite3.Row) -> dict[str, Any]:
    """Normalize a registry row for API / executor consumers."""
    meta: dict[str, Any] = {}
    raw = row["metadata_json"]
    if raw:
        try:
            parsed = json.loads(str(raw))
            if isinstance(parsed, dict):
                meta = parsed
        except json.JSONDecodeError:
            meta = {}
    jid = row["job_event_id"]
    keys = set(row.keys()) if hasattr(row, "keys") else set()
    digest = None
    if "content_digest" in keys:
        digest = row["content_digest"]
    out: dict[str, Any] = {
        "artifact_id": int(row["id"]),
        "job_id": int(row["job_id"]),
        "kind": str(row["kind"]),
        "path": str(row["path"]),
        "generated_at": int(row["generated_at"]),
        "metadata": meta,
        "is_primary": bool(int(row["is_primary"] or 0)),
        "stage": row["stage"],
        "source": row["source"],
        "job_event_id": int(jid) if jid is not None else None,
        "created_at": int(row["created_at"]) if row["created_at"] is not None else None,
        "content_digest": str(digest) if digest else None,
    }
    cat = meta.get("category")
    if cat is not None:
        out["category"] = cat
    tax = meta.get("taxonomy")
    if tax is not None:
        out["taxonomy"] = tax
    role = meta.get("role")
    if role is not None:
        out["role"] = role
    return out


def list_artifacts_for_job(conn: sqlite3.Connection, *, job_id: int) -> list[dict[str, Any]]:
    """Return artifact registry rows for ``job_id`` (empty if table missing or none)."""
    t = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='artifacts' LIMIT 1"
    ).fetchone()
    if t is None:
        return []
    rows = conn.execute(
        """
        SELECT id, job_id, kind, path, generated_at, metadata_json, is_primary,
               stage, source, job_event_id, created_at, content_digest
        FROM artifacts
        WHERE job_id = ?
        ORDER BY is_primary DESC, id ASC
        """,
        (int(job_id),),
    ).fetchall()
    return [_artifact_row_to_public(r) for r in rows]


def sync_job_artifacts_from_success_event(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    job_event_id: int,
    payload: dict[str, Any] | None,
) -> None:
    """
    Replace registry rows for ``job_id`` from a SUCCEEDED event payload.

    **Timeline / audit:** ``job_events`` (especially ``to_status = 'SUCCEEDED'``) holds the verbatim JSON
    snapshot including ``artifacts`` and ``primary_artifact``. Each inserted ``artifacts`` row sets
    ``job_event_id`` to that event so UIs can anchor outputs on the same ledger entry that closed the job.

    **Primary flag:** :func:`utils.job_artifacts.select_primary_artifact` defines SSOT ordering; we also
    accept a matching ``payload["primary_artifact"]`` when present. If no row matches, fall back to the first
    ``analysis_results_json`` row, then the first row.

    **metadata_json:** Stores per-artifact extras not lifted to typed columns (``category``, ``taxonomy``,
    ``role``, forward-compatible fields). Top-level ``kind`` / ``path`` remain columns for indexing.
    """
    from utils.job_artifacts import KIND_ANALYSIS_RESULTS, select_primary_artifact

    t = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='artifacts' LIMIT 1"
    ).fetchone()
    if t is None:
        return
    jid = int(job_id)
    conn.execute("DELETE FROM artifacts WHERE job_id = ?", (jid,))
    if not isinstance(payload, dict):
        return
    arts = payload.get("artifacts")
    if not isinstance(arts, list) or not arts:
        return
    norm = [a for a in arts if isinstance(a, dict)]
    expected = select_primary_artifact(norm)
    declared = payload.get("primary_artifact") if isinstance(payload.get("primary_artifact"), dict) else None
    if expected is not None and declared is not None:
        dk = str(declared.get("kind") or "").strip()
        dp = str(declared.get("path") or "").strip()
        ek = str(expected.get("kind") or "").strip()
        ep = str(expected.get("path") or "").strip()
        if dk != ek or dp != ep:
            declared = None
    primary_ref = expected if expected is not None else declared
    pk = str(primary_ref.get("kind") or "") if primary_ref else ""
    pp = str(primary_ref.get("path") or "") if primary_ref else ""
    now = int(time.time())
    # Indexed columns + JSON snapshot split: anything else (taxonomy, role, category, …) → metadata_json
    core_keys = frozenset({"kind", "path", "generated_at", "stage", "source", "content_digest"})
    for a in arts:
        if not isinstance(a, dict):
            continue
        kind = str(a.get("kind") or "").strip()
        path = str(a.get("path") or "").strip()
        if not kind or not path:
            continue
        try:
            gen = int(a.get("generated_at") or now)
        except (TypeError, ValueError):
            gen = now
        stage = a.get("stage")
        src = a.get("source")
        stage_s = str(stage).strip() if stage not in (None, "") else None
        src_s = str(src).strip() if src not in (None, "") else None
        meta = {k: v for k, v in a.items() if k not in core_keys}
        meta_json = json.dumps(meta, ensure_ascii=False) if meta else None
        is_primary = 1 if (pk and pp and kind == pk and path == pp) else 0
        digest = a.get("content_digest")
        digest_s = str(digest).strip() if digest not in (None, "") else None
        if digest_s is None and (is_primary or kind == KIND_ANALYSIS_RESULTS):
            digest_s = _sha256_file(path)
        conn.execute(
            """
            INSERT INTO artifacts (
              job_id, kind, path, generated_at, metadata_json, is_primary,
              stage, source, job_event_id, created_at, content_digest
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                jid,
                kind,
                path,
                gen,
                meta_json,
                is_primary,
                stage_s,
                src_s,
                int(job_event_id),
                now,
                digest_s,
            ),
        )
    if pk and pp:
        hit = conn.execute(
            "SELECT 1 FROM artifacts WHERE job_id = ? AND is_primary = 1 LIMIT 1",
            (jid,),
        ).fetchone()
        if hit is not None:
            return
    conn.execute(
        """
        UPDATE artifacts SET is_primary = 0 WHERE job_id = ?
        """,
        (jid,),
    )
    row = conn.execute(
        """
        SELECT id FROM artifacts
        WHERE job_id = ? AND kind = ?
        ORDER BY id ASC
        LIMIT 1
        """,
        (jid, KIND_ANALYSIS_RESULTS),
    ).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT id FROM artifacts WHERE job_id = ? ORDER BY id ASC LIMIT 1",
            (jid,),
        ).fetchone()
    if row is not None:
        conn.execute(
            "UPDATE artifacts SET is_primary = 1 WHERE id = ?",
            (int(row["id"]),),
        )


def enrich_job_with_success_artifacts(conn: sqlite3.Connection, job: dict[str, Any]) -> dict[str, Any]:
    """
    Copy job row and add ``output_artifacts`` / ``primary_artifact`` (+ optional ``artifact_lineage``).

    Prefers the ``artifacts`` registry when populated; otherwise falls back to the latest
    ``SUCCEEDED`` ``job_events.payload_json`` (legacy rows / pre-registry DBs).

    ``artifact_lineage`` summarizes how outputs tie to ``job_events`` (registry rows carry
    ``job_event_id`` pointing at the success event written in the same transaction as the sync).
    """
    if str(job.get("status") or "") != "SUCCEEDED":
        return dict(job)
    out = dict(job)
    jid = int(job["id"])
    registry = list_artifacts_for_job(conn, job_id=jid)
    if registry:
        out["output_artifacts"] = registry
        prim = next((x for x in registry if x.get("is_primary")), None)
        if prim is not None:
            out["primary_artifact"] = prim
        ev_ids = sorted(
            {int(x["job_event_id"]) for x in registry if x.get("job_event_id") is not None}
        )
        out["artifact_lineage"] = {
            "source": "artifacts_table",
            "artifact_count": len(registry),
            "provenance_job_event_ids": ev_ids,
            "primary_artifact_id": (prim or {}).get("artifact_id") if isinstance(prim, dict) else None,
        }
        return out

    row = conn.execute(
        """
        SELECT id, payload_json FROM job_events
        WHERE job_id = ? AND to_status = 'SUCCEEDED'
        ORDER BY id DESC
        LIMIT 1
        """,
        (jid,),
    ).fetchone()
    if row is None or not row["payload_json"]:
        return out
    try:
        p = json.loads(str(row["payload_json"]))
    except json.JSONDecodeError:
        return out
    if not isinstance(p, dict):
        return out
    if isinstance(p.get("artifacts"), list):
        out["output_artifacts"] = p["artifacts"]
    if isinstance(p.get("primary_artifact"), dict):
        out["primary_artifact"] = p["primary_artifact"]
    out["artifact_lineage"] = {
        "source": "job_events_payload",
        "provenance_job_event_ids": [int(row["id"])],
        "artifact_count": len(p["artifacts"]) if isinstance(p.get("artifacts"), list) else 0,
        "primary_artifact_id": None,
    }
    return out
