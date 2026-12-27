"""Filter, rank, explain and de-duplicate analyzed photos."""
from __future__ import annotations

import logging
from typing import Any

from services.agent.skills.photo_rows import (
    is_trash_category,
    normalize_category,
    passes_semantic_gate,
    photo_caption,
    photo_dim,
    photo_text,
)
from services.agent.skills.query_terms import expand_query_terms, query_hit_score
from services.diversity_selector import _cluster_map_burst, _trailing_burst_num
from services.gallery_dedupe import (
    apply_gallery_view_dedupe,
    gallery_view_dedupe_settings,
)

logger = logging.getLogger(__name__)

SORT_KEYS = (
    "overall",
    "energy",
    "technical",
    "composition",
    "deliverable_subject",
    "atmosphere_impact",
    "moment_peak",
    "light_color_character",
    "composition_framing",
)
_TRASH_HINTS = ("blur", "blurry", "out of focus", "过曝", "overex", "糊", "失焦", "exposure")
# Argument suffix → score dimension, for the ``min_*`` / ``max_*`` filters.
_BOUNDS = {
    "score": "overall",
    "energy": "energy",
    "technical": "technical",
    "composition": "composition",
}
# Stage3 dims are often missing on older rows — only enforced when the signal exists (>0).
_STAGE3_FLOORS = {
    "min_deliverable": "deliverable_subject",
    "min_atmosphere": "atmosphere_impact",
    "min_moment_peak": "moment_peak",
    "min_exposure_control": "exposure_control",
}


def _valid_weights(ranking_weights: Any) -> dict[str, float]:
    """Known, positive ranking weights only."""
    out: dict[str, float] = {}
    for key, raw in ranking_weights.items() if isinstance(ranking_weights, dict) else ():
        try:
            weight = float(raw)
        except (TypeError, ValueError):
            continue
        if str(key) in SORT_KEYS and weight > 0:
            out[str(key)] = weight
    return out


def ranking_score(row: dict[str, Any], *, sort_by: str, ranking_weights: Any = None) -> float:
    """Return a normalized weighted aesthetic score, or the requested single dimension."""
    weights = _valid_weights(ranking_weights)
    if not weights:
        return photo_dim(row, sort_by)
    weighted = sum(photo_dim(row, key) * weight for key, weight in weights.items())
    return weighted / sum(weights.values())


def _matches(row: dict[str, Any], args: dict[str, Any], blob: str) -> bool:
    for suffix, dim in _BOUNDS.items():
        value = photo_dim(row, dim)
        low, high = args.get(f"min_{suffix}"), args.get(f"max_{suffix}")
        if low is not None and value < float(low):
            return False
        if high is not None and value > float(high):
            return False
    for key, dim in _STAGE3_FLOORS.items():
        if args.get(key) is not None and 0 < photo_dim(row, dim) < float(args[key]):
            return False

    category = str(row.get("category") or "")
    wanted = normalize_category(str(args.get("category") or ""))
    if wanted and normalize_category(category) != wanted:
        return False
    if args.get("exclude_trash") and is_trash_category(category):
        return False
    if args.get("exclude_low_quality") and (
        not passes_semantic_gate(row)
        or any(hint in blob for hint in _TRASH_HINTS)
        or photo_dim(row, "technical") < 5.0
        or photo_dim(row, "overall") < 55.0
    ):
        return False
    tag = str(args.get("tag") or "").strip().lower()
    return not tag or any(tag in str(t).lower() for t in row.get("tags") or [])


def filter_rows(
    rows: list[dict[str, Any]], args: dict[str, Any], *, sort_by: str = "overall"
) -> list[dict[str, Any]]:
    """Rows passing every filter in ``args``, best first.

    Stronger semantic hit first, then requested score, then overall as tie-break.
    """
    excluded = {str(f).lower() for f in args.get("exclude_files") or [] if str(f).strip()}
    terms = expand_query_terms(str(args.get("query") or ""))
    scored: list[tuple[int, float, float, dict[str, Any]]] = []
    for row in rows:
        blob = photo_text(row)
        hits = query_hit_score(blob, terms)
        if str(row.get("file") or "").lower() in excluded or not hits:
            continue
        if not _matches(row, args, blob):
            continue
        score = ranking_score(
            row, sort_by=sort_by, ranking_weights=args.get("ranking_weights")
        )
        scored.append((hits, score, photo_dim(row, "overall"), row))
    scored.sort(key=lambda item: item[:3], reverse=True)
    return [row for *_, row in scored]


def pick_why(
    row: dict[str, Any],
    *,
    sort_by: str,
    recipe: str,
    ranking_weights: Any = None,
    clip_sim: float | None = None,
    matched_terms: list[str] | None = None,
) -> str:
    """One-line explainability for a shortlisted frame."""

    def dim(label: str, key: str) -> str:
        return f"{label} {photo_dim(row, key):.1f}"

    parts = [f"overall {photo_dim(row, 'overall'):.0f}"]
    recipe_base = str(recipe or "").split("+", 1)[0]
    if isinstance(ranking_weights, dict) and ranking_weights:
        weights = sorted(_valid_weights(ranking_weights).items(), key=lambda kv: kv[1], reverse=True)
        parts += [dim(key, key) for key, _ in weights[:3]]
    elif recipe_base == "social" or sort_by == "deliverable_subject":
        parts += [dim("deliverable", "deliverable_subject"), dim("tech", "technical")]
    elif recipe_base == "energy" or sort_by == "atmosphere_impact":
        parts.append(dim("atmosphere", "atmosphere_impact"))
        if photo_dim(row, "energy") > 0:
            parts.append(dim("energy", "energy"))
    elif recipe_base == "peak" or sort_by == "moment_peak":
        parts.append(dim("moment", "moment_peak"))
    elif recipe_base == "deliverable":
        parts.append(dim("deliverable", "deliverable_subject"))
    elif sort_by != "overall" and photo_dim(row, sort_by):
        parts.append(dim(sort_by, sort_by))
    if matched_terms:
        parts.append("match " + "/".join(matched_terms[:3]))
    if clip_sim is not None and clip_sim > 0:
        parts.append(f"clip {clip_sim:.2f}")
    caption = photo_caption(row)
    if caption:
        parts.append(caption[:40])
    return " · ".join(parts)


def dedupe_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep one frame per look-alike cluster, preserving the incoming rank order."""
    if len(rows) < 2:
        return rows
    # ``rows`` already carry semantic relevance order. Dedupe must only suppress
    # look-alikes; sorting by overall here would silently discard query ranking.
    rank = {id(row): len(rows) - index for index, row in enumerate(rows)}
    settings = {**gallery_view_dedupe_settings(None), "enabled": True, "keep_per_cluster": 1}
    try:
        kept, _, _ = apply_gallery_view_dedupe(
            rows, "overall", settings=settings, sort_key_fn=lambda row: float(rank[id(row)])
        )
        return [rows[i] for i in kept if 0 <= i < len(rows)]
    except Exception:
        logger.exception("look-alike dedupe failed; keeping one frame per filename burst")
        return _dedupe_filename_bursts(rows)


def _dedupe_filename_bursts(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fallback: best overall per run of adjacent trailing numbers."""
    ids = [str(row.get("file") or "") for row in rows]
    if all(_trailing_burst_num(name) is None for name in ids):
        return rows
    cluster_of = _cluster_map_burst(ids, burst_window=3)
    best: dict[Any, dict[str, Any]] = {}
    orphans: list[dict[str, Any]] = []
    for row, name in zip(rows, ids):
        cluster = cluster_of.get(name)
        if cluster is None:
            orphans.append(row)
        elif cluster not in best or photo_dim(row, "overall") > photo_dim(best[cluster], "overall"):
            best[cluster] = row
    return sorted(
        [*best.values(), *orphans], key=lambda row: photo_dim(row, "overall"), reverse=True
    )
