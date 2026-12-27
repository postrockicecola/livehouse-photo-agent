"""CLIP text→image retrieval over session previews, and its merge with tag hits."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from services.agent.skills.photo_ranking import ranking_score
from services.agent.skills.photo_rows import photo_dim

# Opt-out: LIVEHOUSE_AGENT_SEMANTIC_FALLBACK=0 disables CLIP text→image paths.
_SEMANTIC_FALLBACK_ENV = "LIVEHOUSE_AGENT_SEMANTIC_FALLBACK"
# Opt-out: LIVEHOUSE_AGENT_SEMANTIC_HYBRID=0 → CLIP only when text search is empty (legacy).
_SEMANTIC_HYBRID_ENV = "LIVEHOUSE_AGENT_SEMANTIC_HYBRID"
SEMANTIC_MIN_SIM = 0.22


def _env_on(name: str) -> bool:
    return (os.environ.get(name) or "1").strip().lower() not in ("0", "false", "no", "off")


def semantic_fallback_enabled() -> bool:
    """Master switch for CLIP text→image (hybrid + legacy fallback). Default on."""
    return _env_on(_SEMANTIC_FALLBACK_ENV)


def semantic_hybrid_enabled() -> bool:
    """When on (default), CLIP runs alongside tag search and results are merged."""
    return semantic_fallback_enabled() and _env_on(_SEMANTIC_HYBRID_ENV)


def _preview_path_for_row(base_dir: str, row: dict[str, Any]) -> Path | None:
    name = str(row.get("file") or "").strip()
    if not name:
        return None
    base = Path(base_dir).expanduser().resolve()
    candidates = [
        base / Path(name).name,
        base / name,
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def clip_rank_rows(
    rows: list[dict[str, Any]],
    *,
    base_dir: str,
    query: str,
    top_k: int,
    min_sim: float = 0.0,
) -> tuple[list[dict[str, Any]], dict[str, float], dict[str, Any]]:
    """Rank preview images by CLIP text similarity.

    Returns ``(rows_in_rank_order, file→similarity, meta)``.
    Slow-shutter / EXIF paths must NOT call this.
    """
    meta: dict[str, Any] = {"retrieval": "clip_text", "attempted": True}
    sims_by_file: dict[str, float] = {}
    q = (query or "").strip()
    if not q or not semantic_fallback_enabled():
        meta["attempted"] = False
        return [], sims_by_file, meta
    try:
        from services.embedding_service import EmbeddingService
    except Exception:
        meta["available"] = False
        return [], sims_by_file, meta
    if not EmbeddingService.is_available():
        meta["available"] = False
        return [], sims_by_file, meta
    meta["available"] = True

    paths: list[Path] = []
    by_name: dict[str, dict[str, Any]] = {}
    for row in rows:
        path = _preview_path_for_row(base_dir, row)
        if path is None:
            continue
        paths.append(path)
        by_name[path.name.lower()] = row
    if not paths:
        meta["n_previews"] = 0
        return [], sims_by_file, meta

    gallery_dir = Path(base_dir).expanduser().resolve()
    cache_dir = gallery_dir / ".clip_text_cache"
    hits = EmbeddingService.find_similar_to_text(
        q,
        paths,
        top_k=max(1, int(top_k)),
        cache_dir=cache_dir,
        vector_db_path=gallery_dir / ".gallery_vectors.sqlite3",
    )
    meta["vector_backend"] = (
        str(hits[0].get("backend") or "unknown") if hits else "sqlite_vec"
    )
    out: list[dict[str, Any]] = []
    hit_sims: list[float] = []
    for hit in hits:
        sim = float(hit.get("similarity") or 0.0)
        if sim < float(min_sim):
            continue
        row = by_name.get(str(hit.get("file_name") or "").lower())
        if row is None:
            continue
        fname = str(row.get("file") or "").strip()
        if not fname:
            continue
        sims_by_file[fname] = sim
        out.append(row)
        hit_sims.append(sim)
    meta["n_previews"] = len(paths)
    meta["min_sim"] = float(min_sim)
    meta["hit_sims"] = hit_sims[:12]
    return out, sims_by_file, meta


def hybrid_merge_rows(
    *,
    rows: list[dict[str, Any]],
    text_hits: list[dict[str, Any]],
    text_scores: dict[str, int],
    clip_sims: dict[str, float],
    pool_files: set[str],
    sort_by: str,
    ranking_weights: Any = None,
    min_sim: float = SEMANTIC_MIN_SIM,
    allow_clip_only: bool = True,
) -> list[dict[str, Any]]:
    """Union tag hits + CLIP hits (above *min_sim*), re-rank with score dims."""
    row_by_file = {str(r.get("file") or ""): r for r in rows if str(r.get("file") or "").strip()}
    cand: dict[str, dict[str, Any]] = {}
    for r in text_hits:
        f = str(r.get("file") or "").strip()
        if f:
            cand[f] = r
    for f, sim in clip_sims.items():
        if not allow_clip_only and f not in cand:
            continue
        if float(sim) < float(min_sim):
            continue
        if pool_files and f not in pool_files:
            continue
        if f not in cand and f in row_by_file:
            cand[f] = row_by_file[f]
    if not cand:
        return []

    def _rank_key(r: dict[str, Any]) -> tuple[float, float, float, float]:
        f = str(r.get("file") or "")
        t = float(text_scores.get(f, 0))
        c = float(clip_sims.get(f, 0.0))
        aes = ranking_score(r, sort_by=sort_by, ranking_weights=ranking_weights)
        overall = photo_dim(r, "overall")
        text_boost = 1.25 if t > 0 else 0.0
        return (
            text_boost + c * 2.0 + aes / 50.0 + min(t, 24.0) / 24.0 + overall / 200.0,
            c,
            aes,
            overall,
        )

    return sorted(cand.values(), key=_rank_key, reverse=True)
