"""Learned taste scores stored beside a show, read by the Gallery (no numpy/torch needed)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from utils.runtime_paths import resolve_runtime_file, runtime_dir

TASTE_SCORES_FILENAME = "taste_scores.json"


def write_taste_scores(
    previews_dir: str | Path, scores: dict[str, float], *, learned_from: list[str]
) -> Path:
    path = runtime_dir(previews_dir, create=True) / TASTE_SCORES_FILENAME
    doc = {"version": 1, "learned_from": learned_from, "scores": scores}
    path.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    return path


def read_taste_scores(previews_dir: str | Path) -> dict[str, float] | None:
    """Frame stem -> score, or None when this show has not been ranked."""
    path = resolve_runtime_file(previews_dir, TASTE_SCORES_FILENAME)
    if path is None:
        return None
    try:
        scores = json.loads(path.read_text(encoding="utf-8"))["scores"]
        return {str(k): float(v) for k, v in scores.items()} or None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def taste_sort_metric(row: dict[str, Any], scores: dict[str, float]) -> float:
    stem = Path(str(row.get("file") or row.get("path") or "")).stem
    return scores.get(stem, float("-inf"))
