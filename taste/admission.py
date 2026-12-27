"""Order Stage3 candidates by learned taste, before any VLM call.

Runs inside the analyze job, so every failure returns None and admission keeps its heuristic order.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from taste.model import TasteModel, features

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _settings(config: Mapping[str, Any]) -> Mapping[str, Any]:
    processing = config.get("processing") or {}
    gating = processing.get("stage3_gating") or {}
    if processing.get("score_all_images") or gating.get("strategy") != "coverage_budget":
        return {}
    return (gating.get("candidate_selection") or {}).get("taste") or {}


def score_rows(model: TasteModel, rows: Sequence[Mapping[str, Any]], emb: np.ndarray) -> np.ndarray:
    """Taste score per Stage2 row. Rows must be in capture (file name) order."""
    heuristic = [0.6 * float(r["tech_score"]) + 0.4 * float(r["fast_score"]) for r in rows]
    laplacian = [(r.get("debug_info") or {}).get("laplacian_var") for r in rows]
    sharp = np.array([np.nan if v is None else float(v) for v in laplacian])
    return model.score(features(emb, np.array(heuristic), sharp))


def taste_priority(
    rows: Sequence[Mapping[str, Any]], source_dir: Path, config: Mapping[str, Any]
) -> dict[str, float] | None:
    """file_name -> taste score, or None when disabled, untrained or broken."""
    settings = _settings(config)
    if not settings.get("enabled") or not rows:
        return None
    path = Path(settings.get("model_path") or ".runtime/taste/model.npz")
    path = path if path.is_absolute() else REPO_ROOT / path
    if not path.is_file():
        logger.info("[taste] no model at %s; run python -m taste.train. Using heuristic order", path)
        return None
    try:
        from taste.embed import encode_isolated

        started = time.perf_counter()
        model = TasteModel.load(path)
        ordered = sorted(rows, key=lambda r: str(r["file_name"]))
        emb = encode_isolated([Path(source_dir) / str(r["file_name"]) for r in ordered])
        scores = score_rows(model, ordered, emb)
        logger.info(
            "[taste] ranked %s candidates from %s shows (latest %s) in %.1fs",
            len(ordered), len(model.shows), model.shows[-1], time.perf_counter() - started,
        )
        return {str(r["file_name"]): float(s) for r, s in zip(ordered, scores)}
    except Exception:
        logger.warning("[taste] ranking failed; using heuristic order", exc_info=True)
        return None
