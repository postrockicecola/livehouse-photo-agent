"""Gallery search / stats / select / score-gap skills."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from services.agent.gallery_search_defaults import load_search_recipes
from services.agent.skills.base import SkillResult
from services.agent.skills.clip_search import (
    SEMANTIC_MIN_SIM,
    clip_rank_rows,
    hybrid_merge_rows,
    semantic_hybrid_enabled,
)
from services.agent.skills.photo_ranking import (
    SORT_KEYS,
    dedupe_rows,
    filter_rows,
    pick_why,
)
from services.agent.skills.photo_rows import (
    KNOWN_CATEGORIES,
    is_pipeline_tag,
    load_rows,
    passes_semantic_gate,
    photo_caption,
    photo_dim,
    photo_record,
    photo_text,
)
from services.agent.skills.query_terms import (
    expand_query_terms,
    matched_query_terms,
    query_hit_score,
    query_requires_text_grounding,
)
from services.agent.skills.slow_shutter import search_slow_shutter, wants_slow_shutter
from utils.gallery_curation import read_gallery_curation, write_gallery_curation

_RECIPE_ENUM = (
    "shortlist",
    "social",
    "energy",
    "peak",
    "deliverable",
    "quality",
    "dedupe",
    "sort",
    "custom",
)
# Retrieval mode → recipe suffix, label without a recipe, and note for the user.
_CLIP_LABELS = {
    "hybrid": ("hybrid", "hybrid", "（标签/caption + CLIP 混合检索）"),
    "clip": ("clip", "clip_text", "（文本无命中，CLIP 语义召回）"),
}


@dataclass
class _Retrieval:
    rows: list[dict[str, Any]]
    mode: str  # recipe | text | hybrid | clip
    clip_sims: dict[str, float] = field(default_factory=dict)
    clip_meta: dict[str, Any] = field(default_factory=dict)


def _limit(args: dict[str, Any], *, default: int) -> int:
    try:
        limit = int(args.get("limit") or default)
    except (TypeError, ValueError):
        limit = default
    return max(1, min(100, limit))


def _with_recipe_defaults(args: dict[str, Any]) -> dict[str, Any]:
    """Merge the named recipe under the explicit args (incl. router-rich filters)."""
    explicit = {key: value for key, value in args.items() if value is not None}
    name = str(explicit.get("recipe") or "").strip()
    recipe = dict(load_search_recipes().get(name) or {}) if name != "custom" else {}
    if "default_limit" in recipe:
        recipe["limit"] = recipe.pop("default_limit")
    return {**recipe, **explicit}


def _tag_counts(rows: list[dict[str, Any]]) -> Counter[str]:
    return Counter(str(tag) for row in rows for tag in row.get("tags") or [])


def _explain_no_hits(rows: list[dict[str, Any]]) -> tuple[dict[str, Any], str]:
    """Session facts that let the model explain an empty result without inventing photos."""
    captions = [caption for caption in map(photo_caption, rows) if caption]
    with_content = sum(
        1
        for row in rows
        if photo_caption(row)
        or any(str(t).strip() and not is_pipeline_tag(t) for t in row.get("tags") or [])
    )
    facts: dict[str, Any] = {
        "categories": dict(
            Counter(cat for r in rows if (cat := str(r.get("category") or "").strip()))
        ),
        "session_size": len(rows),
        "vlm_content_count": with_content,
        "pipeline_tags_only": with_content == 0,
    }
    if not with_content:
        # Only pipeline labels exist: do not hand the model tag lists it can misquote
        # as semantic content (AI_Best_* / stage3_skipped).
        return {**facts, "tag_status": "not_available", "tags_empty": True}, (
            f" No semantic hits. Session has {len(rows)} photo(s) but VLM content "
            "tags/captions are not available (Stage2/Stage3 skip labels only). "
            "Text search cannot match 鼓手/吉他手; re-run Stage3/VLM on keepers."
        )
    top_tags = [
        {"tag": tag, "count": count} for tag, count in _tag_counts(rows).most_common(12)
    ]
    semantic_tags = [row for row in top_tags if not is_pipeline_tag(row["tag"])]
    facts |= {
        "tag_status": "available",
        "top_tags": top_tags,
        "semantic_tags": semantic_tags,
        "caption_samples": [caption[:120] for caption in captions[:8]],
        "tags_empty": not top_tags,
    }
    return facts, (
        " No semantic hits for this query in tags/captions. "
        f"Session has {with_content}/{len(rows)} photos with VLM content; "
        f"semantic tags seen: {[row['tag'] for row in semantic_tags[:8]] or 'none'}."
    )


class GallerySearchSkill:
    name = "gallery_search"
    description = (
        "Search the current session's analyzed photos. Prefer a named recipe "
        "(social/energy/peak/deliverable/shortlist/quality/dedupe/sort) plus optional "
        "free-text query and limit. Free-text uses tag/caption synonyms hybrid-merged with "
        "CLIP text→image, then re-ranked by recipe score dims. Returns top-N with why lines."
    )
    # Narrow model-facing schema — rich filters still accepted from intent_router via run().
    parameters = {
        "type": "object",
        "properties": {
            "recipe": {
                "type": "string",
                "enum": list(_RECIPE_ENUM),
                "description": "Named shortlist recipe (preferred over raw score dials).",
            },
            "query": {
                "type": "string",
                "description": (
                    "Free-text query. Tag/caption synonyms + CLIP hybrid (not for 慢门 EXIF)."
                ),
            },
            "tag": {"type": "string", "description": "Only photos whose tags contain this substring."},
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 100,
                "description": "Max rows (default from recipe or 20).",
            },
            "category": {
                "type": "string",
                "enum": list(KNOWN_CATEGORIES),
                "description": "Optional score-band bucket: best / keep / trash.",
            },
        },
        "additionalProperties": False,
    }

    def __init__(self, base_dir: str) -> None:
        self._base_dir = base_dir

    def run(self, args: dict[str, Any]) -> SkillResult:
        rows = load_rows(self._base_dir)
        if not rows:
            return SkillResult(
                ok=True,
                output="No analyzed photos found in this session.",
                metadata={"rows": [], "count": 0},
            )

        args = _with_recipe_defaults(args)
        query = str(args.get("query") or "").strip()
        limit = _limit(args, default=20)
        if wants_slow_shutter(query):
            return search_slow_shutter(rows, base_dir=self._base_dir, limit=limit)

        sort_by = str(args.get("sort_by") or "")
        if sort_by not in SORT_KEYS:
            sort_by = "overall"
        weights = args.get("ranking_weights")
        goal = args.get("selection_goal")
        goal_style = str(goal.get("style") or "") if isinstance(goal, dict) else ""
        sort_label = f"{goal_style} composite" if weights and goal_style else sort_by

        found = self._retrieve(rows, args, query=query, sort_by=sort_by, limit=limit)
        recipe = str(args.get("recipe") or "custom")
        rationale = str(args.get("rationale") or f"按 {sort_label} 排序")
        if found.mode in _CLIP_LABELS:
            suffix, standalone, note = _CLIP_LABELS[found.mode]
            recipe = standalone if recipe == "custom" else f"{recipe}+{suffix}"
            rationale += note

        # Free-text agent searches should return visual choices, not adjacent burst frames.
        # Model-facing calls commonly provide only ``query`` + ``limit`` (no recipe), so
        # default those searches to dedupe while preserving an explicit router override.
        dedupe = bool(args.get("dedupe_burst", query))
        matched = dedupe_rows(found.rows) if dedupe else found.rows

        terms = expand_query_terms(query)
        top = []
        for row in matched[:limit]:
            clip_sim = found.clip_sims.get(str(row.get("file") or "").strip())
            hits = matched_query_terms(photo_text(row), terms)
            extra: dict[str, Any] = {
                "why": pick_why(
                    row,
                    sort_by=sort_by,
                    recipe=recipe,
                    ranking_weights=weights,
                    clip_sim=clip_sim,
                    matched_terms=hits,
                )
            }
            if clip_sim is not None:
                extra["clip_sim"] = round(clip_sim, 4)
            if hits:
                extra["matched_terms"] = hits
            top.append(photo_record(row, extra=extra))

        named = [record for record in top if record["file"]]
        summary = (
            f"{len(matched)} photo(s) matched; showing top {len(top)} by {sort_label}."
            f" recipe={recipe}. retrieval={found.mode}. {rationale}"
        )
        meta: dict[str, Any] = {
            "rows": top,
            "count": len(matched),
            "files": [str(record["file"]) for record in named],
            "ui_action": "search",
            "query_terms": terms[:24],
            "recipe": recipe,
            "rationale": rationale,
            "sort_by": sort_label,
            "pick_reasons": [{"file": str(r["file"]), "why": r["why"]} for r in named],
            "retrieval": found.mode,
            "dedupe_burst": dedupe,
            "dedupe_removed_count": len(found.rows) - len(matched),
        }
        if isinstance(goal, dict):
            meta["selection_goal"] = goal
        if isinstance(weights, dict):
            meta["ranking_weights"] = weights
        if found.clip_meta.get("attempted"):
            key = "semantic_hybrid" if found.mode == "hybrid" else "semantic_fallback"
            meta[key] = found.clip_meta
        if not matched:
            facts, note = _explain_no_hits(rows)
            meta |= facts
            summary += note
        return SkillResult(ok=True, output=summary, metadata=meta)

    def _retrieve(
        self,
        rows: list[dict[str, Any]],
        args: dict[str, Any],
        *,
        query: str,
        sort_by: str,
        limit: int,
    ) -> _Retrieval:
        """Structured filters only, or tag/caption hits merged with CLIP for free text."""
        # Aesthetic / category gates without the free-text clause.
        pool = filter_rows(rows, {**args, "query": None}, sort_by=sort_by)
        if not query:
            return _Retrieval(pool, "recipe")

        text_hits = filter_rows(rows, args, sort_by=sort_by)
        # Hard quality gates must never be widened by CLIP; softer ones may be when empty.
        fail_closed = any(args.get(k) for k in ("exclude_low_quality", "exclude_files")) or any(
            args.get(k) is not None
            for k in ("min_exposure_control", "min_technical", "min_moment_peak", "min_deliverable")
        )
        clip_pool = pool if (pool or fail_closed) else rows

        if not semantic_hybrid_enabled():
            if text_hits:
                return _Retrieval(text_hits, "text")
            clip_rows, _, clip_meta = clip_rank_rows(
                clip_pool,
                base_dir=self._base_dir,
                query=query,
                top_k=limit,
                min_sim=SEMANTIC_MIN_SIM,
            )
            return _Retrieval(clip_rows, "clip" if clip_rows else "text", clip_meta=clip_meta)

        _, clip_sims, clip_meta = clip_rank_rows(
            clip_pool, base_dir=self._base_dir, query=query, top_k=max(limit * 4, 32)
        )
        terms = expand_query_terms(query)
        merged = hybrid_merge_rows(
            rows=pool if fail_closed else rows,
            text_hits=text_hits,
            text_scores={
                str(r.get("file") or "").strip(): query_hit_score(photo_text(r), terms)
                for r in text_hits
            },
            clip_sims=clip_sims,
            pool_files={str(r["file"]) for r in pool if str(r.get("file") or "").strip()},
            sort_by=sort_by,
            ranking_weights=args.get("ranking_weights"),
            allow_clip_only=not query_requires_text_grounding(query) or not text_hits,
        )
        mode = "text"
        if merged and clip_sims:
            mode = "hybrid" if text_hits else "clip"
        return _Retrieval(merged, mode, clip_sims, clip_meta)


class GalleryStatsSkill:
    name = "gallery_stats"
    description = (
        "Summary statistics for the current session's analyzed photos: total count, "
        "counts per category, overall-score buckets, mean score, and the most common tags."
    )
    parameters = {"type": "object", "properties": {}, "additionalProperties": False}

    def __init__(self, base_dir: str) -> None:
        self._base_dir = base_dir

    def run(self, args: dict[str, Any]) -> SkillResult:
        rows = load_rows(self._base_dir)
        total = len(rows)
        if total == 0:
            return SkillResult(ok=True, output="No analyzed photos found in this session.", metadata={"total": 0})

        scores = [photo_dim(row, "overall") for row in rows]
        by_category = dict(Counter(str(row.get("category") or "uncategorized") for row in rows))
        buckets = {
            "0-60": sum(score < 60 for score in scores),
            "60-90": sum(60 <= score < 90 for score in scores),
            "90-100": sum(score >= 90 for score in scores),
        }
        meta = {
            "total": total,
            "mean_overall": round(sum(scores) / total, 1),
            "by_category": by_category,
            "score_buckets": buckets,
            "top_tags": [
                {"tag": tag, "count": count} for tag, count in _tag_counts(rows).most_common(10)
            ],
        }
        summary = (
            f"{total} analyzed photos; mean overall {meta['mean_overall']}. "
            f"Buckets: {buckets}. Categories: {by_category}."
        )
        return SkillResult(ok=True, output=summary, metadata=meta)


class ExplainPhotoSkill:
    name = "explain_photo"
    description = (
        "Return the full analysis for ONE photo by file name (exact, basename, or substring "
        "match): its overall + per-dimension scores, category (keep/discard bucket), tags, "
        "and the VLM caption/commentary — i.e. why it was scored the way it was."
    )
    parameters = {
        "type": "object",
        "properties": {"file": {"type": "string", "description": "Photo file name or a substring of it."}},
        "required": ["file"],
        "additionalProperties": False,
    }

    def __init__(self, base_dir: str) -> None:
        self._base_dir = base_dir

    def run(self, args: dict[str, Any]) -> SkillResult:
        query = str(args.get("file") or "").strip()
        if not query:
            return SkillResult(ok=False, error="'file' must be a non-empty string")
        rows = load_rows(self._base_dir)
        ql = query.lower()

        exact = [r for r in rows if str(r.get("file") or "").lower() == ql]
        substr = exact or [r for r in rows if ql in str(r.get("file") or "").lower()]
        if not substr:
            return SkillResult(ok=False, error=f"no photo matching {query!r} in this session")
        if len(substr) > 1 and not exact:
            names = [r.get("file") for r in substr[:8]]
            return SkillResult(
                ok=False,
                error=f"{len(substr)} photos match {query!r}; be more specific",
                metadata={"candidates": names},
            )
        rec = photo_record(substr[0])
        summary = (
            f"{rec['file']}: overall {rec['overall_score']} "
            f"(E {rec['energy']} / T {rec['technical']} / C {rec['composition']}), "
            f"category {rec['category']}. {rec['caption']}"
        )
        return SkillResult(ok=True, output=summary, metadata={"photo": rec})


class GallerySelectSkill:
    name = "gallery_select"
    description = (
        "Apply a selection to the Gallery: mark the given files as liked / 初选. "
        "Use after gallery_search when the user asks to 选出 / 初选 / 标出来. "
        "Pass file names from a previous search result."
    )
    parameters = {
        "type": "object",
        "properties": {
            "files": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Catalog basenames to select (liked).",
            },
            "replace": {
                "type": "boolean",
                "description": "If true, replace current selection; else merge (default true).",
            },
        },
        "required": ["files"],
        "additionalProperties": False,
    }

    def __init__(self, base_dir: str) -> None:
        self._base_dir = base_dir

    def run(self, args: dict[str, Any]) -> SkillResult:
        files = [str(f).strip() for f in (args.get("files") or []) if str(f).strip()]
        if not files:
            return SkillResult(ok=False, error="'files' must be a non-empty list of basenames")

        rows = {str(row.get("file") or ""): row for row in load_rows(self._base_dir)}
        missing = [f for f in files if f not in rows]
        blocked = [f for f in files if f in rows and not passes_semantic_gate(rows[f])]
        valid = [f for f in files if f in rows and f not in blocked]
        if not valid:
            return SkillResult(
                ok=False,
                error="没有通过 Stage 3 语义门禁的照片可进入自动精选",
                metadata={"missing": missing, "semantic_gate_blocked": blocked},
            )

        keys = valid
        if args.get("replace") is not None and not args["replace"]:
            existing = (read_gallery_curation(self._base_dir) or {}).get("selected_keys") or []
            kept = [f for f in existing if f in rows and passes_semantic_gate(rows[f])]
            keys = list(dict.fromkeys([*kept, *valid]))

        if write_gallery_curation(self._base_dir, selected_keys=keys) is None:
            return SkillResult(ok=False, error="failed to write gallery_curation.json")

        ignored = len(missing) + len(blocked)
        summary = f"已选中 {len(keys)} 张作为初选" + (
            f"（忽略 {ignored} 张未知或未通过语义门禁的照片）"
            if ignored
            else ""
        ) + "。"
        return SkillResult(
            ok=True,
            output=summary,
            metadata={
                "selected_keys": keys,
                "files": keys,
                "count": len(keys),
                "missing": missing,
                "semantic_gate_blocked": blocked,
                "ui_action": "reload_curation",
            },
        )


class MarkScoreGapSkill:
    name = "mark_score_gap"
    description = (
        "Find photos with high technical score but mediocre composition (or similar gaps), "
        "return them, and optionally select them in Gallery so they are highlighted."
    )
    parameters = {
        "type": "object",
        "properties": {
            "min_technical": {"type": "number", "description": "Default 7.5"},
            "max_composition": {"type": "number", "description": "Default 6.5"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            "select": {"type": "boolean", "description": "Also mark as liked selection (default true)."},
        },
        "additionalProperties": False,
    }

    def __init__(self, base_dir: str) -> None:
        self._base_dir = base_dir

    def run(self, args: dict[str, Any]) -> SkillResult:
        min_t = float(args.get("min_technical") if args.get("min_technical") is not None else 7.5)
        max_c = float(args.get("max_composition") if args.get("max_composition") is not None else 6.5)
        limit = _limit(args, default=30)
        select = True if args.get("select") is None else bool(args.get("select"))

        rows = load_rows(self._base_dir)
        hit = [
            r
            for r in rows
            if photo_dim(r, "technical") >= min_t and photo_dim(r, "composition") <= max_c
        ]
        hit.sort(key=lambda r: (photo_dim(r, "technical") - photo_dim(r, "composition")), reverse=True)
        top = [photo_record(r) for r in hit[:limit]]
        files = [str(r["file"]) for r in top if r.get("file")]

        selected_keys: list[str] = []
        if select and files:
            sel = GallerySelectSkill(self._base_dir).run({"files": files, "replace": True})
            if sel.ok:
                selected_keys = list((sel.metadata or {}).get("selected_keys") or files)

        summary = (
            f"找到 {len(hit)} 张技术分≥{min_t} 且构图≤{max_c}；展示 {len(top)} 张"
            + ("，已在 Gallery 标出。" if selected_keys else "。")
        )
        return SkillResult(
            ok=True,
            output=summary,
            metadata={
                "rows": top,
                "count": len(hit),
                "files": files,
                "selected_keys": selected_keys,
                "ui_action": "reload_curation" if selected_keys else "search",
            },
        )

