"""Read one session's analyzed photos: rows, scores, captions, categories."""
from __future__ import annotations

from typing import Any

from services.result_service import load_raw_results, normalize_scores

# Canonical category labels written into ``analysis_results.json`` by
# ``gallery_integration`` (keys of ``paths.folders``). Disk folder *names* often
# look like ``AI_Best_90+`` (see ``configs/livehouse.yaml``), but the JSON field
# is the short form. Historical rows / tests may still store the AI_* folder name
# in ``category`` — treat those as aliases, not a second taxonomy.
KNOWN_CATEGORIES = ("best", "keep", "trash")
_CATEGORY_ALIASES = {
    "best": "best",
    "keep": "keep",
    "trash": "trash",
    "ai_best_90+": "best",
    "ai_keep_60-90": "keep",
    "ai_trash_below60": "trash",
    "ai_best": "best",
    "ai_keep": "keep",
    "ai_trash": "trash",
}
# Pipeline / Stage2/3 ops labels — not VLM semantic content tags.
_PIPELINE_TAGS = frozenset(
    {
        "low_quality",
        "stage2_prefilter",
        "technical_issue",
        "stage3_skipped_gating",
        "near_duplicate",
        "stage2_dedup",
        "semantic_reject",
        "semantic_gate_unresolved",
    }
)
_BOILERPLATE_REASON_PREFIXES = (
    "near-duplicate",
    "stage3 skipped",
    "stage 2",
    "vlm skipped",
    "technical issue:",
)
_RECORD_DIMS = (
    "energy",
    "technical",
    "composition",
    "deliverable_subject",
    "atmosphere_impact",
    "moment_peak",
)
# A legacy row without ``semantic_gate`` counts as judged once Stage3 filled all of these.
_STAGE3_DIMENSIONS = frozenset(
    {
        "focus_sharpness",
        "exposure_control",
        "noise_cleanliness",
        "composition_framing",
        "light_color_character",
        "moment_peak",
        "atmosphere_impact",
        "deliverable_subject",
    }
)


def load_rows(base_dir: str) -> list[dict[str, Any]]:
    """Fresh, normalized rows from the session's analysis_results.json."""
    out: list[dict[str, Any]] = []
    for raw in load_raw_results(base_dir):
        if not isinstance(raw, dict):
            continue
        row = dict(raw)
        try:
            normalize_scores(row)
        except Exception:
            continue
        out.append(row)
    return out


def is_boilerplate_reason(text: str) -> bool:
    s = (text or "").strip().lower()
    if not s:
        return True
    return any(s.startswith(p) for p in _BOILERPLATE_REASON_PREFIXES)


def is_pipeline_tag(tag: str) -> bool:
    return str(tag).strip().lower() in _PIPELINE_TAGS


def normalize_category(raw: str) -> str:
    """Map folder-style / legacy labels onto canonical ``best|keep|trash``.

    ``AI_Best_90+`` / ``AI_Keep_60-90`` / ``AI_Trash_Below60`` are the on-disk folder
    names from ``paths.folders``; ``best`` / ``keep`` / ``trash`` are the values
    written into ``analysis_results.json``. Same score-band buckets — not two taxonomies.
    Unknown strings are returned stripped (filter will fail closed on mismatch).
    """
    s = str(raw or "").strip()
    if not s:
        return ""
    return _CATEGORY_ALIASES.get(s.lower(), s)


def is_trash_category(raw: str) -> bool:
    return normalize_category(raw) == "trash" or "trash" in str(raw or "").lower()


def passes_semantic_gate(row: dict[str, Any]) -> bool:
    """Apply active gate policy while accepting complete legacy Stage3 records."""
    gate = row.get("semantic_gate")
    if not isinstance(gate, dict):
        dimensions = row.get("dimensions")
        return isinstance(dimensions, dict) and _STAGE3_DIMENSIONS.issubset(dimensions)
    if str(gate.get("mode") or "").strip().lower() not in {"soft", "hard"}:
        return True
    return str(gate.get("status") or "").strip().lower() == "pass"


def _reasons(row: dict[str, Any]) -> tuple[str, str, str]:
    """``(zh, en, plain)`` commentary, blank where it is only a pipeline skip notice."""
    bilingual = row.get("reason_bilingual")
    if not isinstance(bilingual, dict):
        bilingual = {}
    texts = (bilingual.get("zh"), bilingual.get("en"), row.get("reason"))
    zh, en, plain = ("" if is_boilerplate_reason(str(t or "")) else str(t) for t in texts)
    return zh, en, plain


def photo_caption(row: dict[str, Any]) -> str:
    return next(filter(None, _reasons(row)), "")


def photo_dim(row: dict[str, Any], key: str) -> float:
    """Read a score / Stage3 dimension from flattened or nested row fields."""
    if key == "overall":
        candidates = [row.get("overall_score")]
    else:
        nested = (row, row.get("scores"), row.get("dimensions"))
        candidates = [part.get(key) for part in nested if isinstance(part, dict)]
    for value in candidates:
        if value is None:
            continue
        try:
            return float(value or 0.0)
        except (TypeError, ValueError):
            continue
    return 0.0


def photo_text(row: dict[str, Any]) -> str:
    """Lower-cased tags, moods and commentary that free-text queries match against."""
    tags = [str(t) for t in row.get("tags") or [] if not is_pipeline_tag(str(t))]
    moods = [str(t) for t in row.get("mood_tags") or []]
    return " ".join((*tags, *moods, *_reasons(row))).lower()


def photo_record(row: dict[str, Any], *, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Compact, model-friendly view of one photo."""
    moods = [str(t) for t in row.get("mood_tags") or [] if str(t).strip()]
    return {
        "file": row.get("file"),
        "overall_score": round(photo_dim(row, "overall"), 1),
        **{key: round(photo_dim(row, key), 1) for key in _RECORD_DIMS},
        "category": row.get("category"),
        "tags": [t for t in row.get("tags") or [] if not is_pipeline_tag(str(t))],
        "caption": photo_caption(row),
        **({"mood_tags": moods} if moods else {}),
        **(extra or {}),
    }
