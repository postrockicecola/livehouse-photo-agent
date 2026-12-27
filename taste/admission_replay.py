#!/usr/bin/env python3
"""Replay the production Stage3 admission rule with and without taste, at the same VLM budget.

    python -m taste.admission_replay --archive /path/to/Livehouse_Archive

Stage1/2 is recomputed with the current code, since stored rows predate it. That costs about
0.02 s per frame on 8 cores the first time (12 minutes for the default shows) and is then cached.
"""
from __future__ import annotations

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from itertools import groupby
from pathlib import Path

import numpy as np

from taste.admission import score_rows
from taste.embed import show_embeddings
from taste.labels import Show, load_shows
from taste.model import TasteModel, show_features
from taste.replay import HOLDOUT_FROM, MIN_HISTORY, _paired_gain
from taste.train import CACHE

CONFIG = "configs/livehouse.yaml"
MAX_DEV_FRAMES = 1600  # keeps the one-off Stage2 recompute affordable
MOMENT_HAMMING = 10
_DEBUG_KEYS = ("laplacian_var", "brightness", "saturation", "aspect_ratio", "capture_time", "ambiguous_tags")


def _stage2_row(path: str) -> dict:
    import cv2

    from engine.operators.image_processor import ImageProcessor
    from engine.operators.stage2_prefilter import assess_stage2_per_image
    from services import jpeg_exif_orientation
    from services.processor.pipeline_image_ops import assess_stage1_opencv, passes_stage2_thresholds
    from utils.config_loader import ConfigLoader

    cv2.setNumThreads(1)
    # Orientation only affects display fields; skipping its subprocess per frame changes no score.
    jpeg_exif_orientation._orientation_from_exiftool = lambda *_: None
    config = ConfigLoader.load(CONFIG)
    row = {"file_name": Path(path).name, "ok": False, "phash": 0}
    try:
        img, _ = ImageProcessor._read_bgr(path)
    except cv2.error:  # truncated file
        return row
    if img is None:
        return row
    ok, _, tech, debug = assess_stage1_opencv(config, path, img_bgr=img)
    if not ok:
        return row
    s2 = assess_stage2_per_image(path, config, tech_score=tech, debug_info=debug, img_bgr=img)
    debug = {**debug, **s2.debug_extra}
    return {
        "file_name": row["file_name"],
        "tech_score": tech,
        "fast_score": s2.fast_score,
        "phash": int(s2.phash),
        "ok": bool(s2.prefilter_ok and passes_stage2_thresholds(config, tech, s2.fast_score, debug_info=debug)),
        "debug_info": {k: debug[k] for k in _DEBUG_KEYS if k in debug},
    }


def stage2_rows(show: Show, pool: ProcessPoolExecutor, cache: Path) -> list[dict]:
    path = cache / "stage2" / f"{show.key}.json"
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    files = {p.stem: str(p) for p in show.previews_dir.glob("*.[jJ][pP][gG]")}
    rows = list(pool.map(_stage2_row, [files[s] for s in show.frames], chunksize=8))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows), encoding="utf-8")
    return rows


def coverage(kept: list[dict], phash: dict[str, int], delivered: set[str]) -> dict:
    """Delivered frames admitted, and delivered moments with any near-duplicate admitted."""
    stems = {Path(r["file_name"]).stem for r in kept}
    hashes = [phash[s] for s in stems if phash.get(s)]

    def found(stem: str) -> bool:
        mine = phash.get(stem)
        return stem in stems or bool(
            mine and any((mine ^ h).bit_count() <= MOMENT_HAMMING for h in hashes)
        )

    exact = len(stems & delivered)
    return {
        "delivered_admitted": exact,
        "exact": round(exact / len(delivered), 4),
        "moment": round(sum(map(found, delivered)) / len(delivered), 4),
    }


def compare(show: Show, all_rows: list[dict], emb: np.ndarray, model: TasteModel, config: dict) -> dict:
    from services.processor.pipeline_image_ops import apply_stage3_candidates_gating

    index = {stem: i for i, stem in enumerate(show.frames)}
    rows = sorted((r for r in all_rows if r["ok"]), key=lambda r: r["file_name"])
    scores = score_rows(model, rows, emb[[index[Path(r["file_name"]).stem] for r in rows]])
    priority = {r["file_name"]: float(s) for r, s in zip(rows, scores)}
    phash = {Path(r["file_name"]).stem: int(r.get("phash") or 0) for r in all_rows}
    base, _, _ = apply_stage3_candidates_gating(rows, config=config)
    taste, _, _ = apply_stage3_candidates_gating(rows, config=config, priority=priority)
    return {
        "show": show.date,
        "split": "holdout" if show.date >= HOLDOUT_FROM else "dev",
        "frames": len(show.frames),
        "delivered": len(show.delivered),
        "vlm_calls": len(base),
        "heuristic": coverage(base, phash, show.delivered),
        "taste": coverage(taste, phash, show.delivered),
    }


def summarize(rows: list[dict]) -> dict:
    out: dict = {
        "shows": len(rows),
        **{k: sum(r[k] for r in rows) for k in ("frames", "delivered", "vlm_calls")},
    }
    for name in ("heuristic", "taste"):
        out[f"delivered_admitted_{name}"] = sum(r[name]["delivered_admitted"] for r in rows)
    for kind in ("moment", "exact"):
        by = {n: [r[n][kind] for r in rows] for n in ("heuristic", "taste")}
        out[kind] = {
            **{n: round(float(np.mean(v)), 4) for n, v in by.items()},
            "taste_minus_heuristic": _paired_gain(by["taste"], by["heuristic"]),
        }
    return out


def replay_admission(shows: list[Show], cache: Path = CACHE) -> list[dict]:
    from utils.config_loader import ConfigLoader

    config = ConfigLoader.load(CONFIG)
    model, out = TasteModel(), []
    with ProcessPoolExecutor(8) as pool:
        for date, same_day in groupby(shows, key=lambda s: s.date):
            learned = []
            for show in same_day:
                emb = show_embeddings(show, cache)
                wanted = date >= HOLDOUT_FROM or len(show.frames) <= MAX_DEV_FRAMES
                # Never-analyzed holdout shows stay training-only, as in taste.replay.
                if wanted and len(model.shows) >= MIN_HISTORY and (show.scores or date < HOLDOUT_FROM):
                    out.append(compare(show, stage2_rows(show, pool, cache), emb, model, config))
                y = np.array([f in show.delivered for f in show.frames])
                learned.append((show.key, show_features(show, emb, "heuristic"), y))
            for item in learned:
                model.update(*item)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--archive", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=Path("reports/taste/admission.json"))
    args = ap.parse_args()
    rows = replay_admission(load_shows(args.archive))
    report = {
        "schema_version": "taste_admission.v1",
        "protocol": {
            "rule": "coverage_budget from configs/livehouse.yaml, identical VLM call count in both arms",
            "split": "train on strictly earlier dates; design fixed on dev shows; holdout rerun "
            "once to separate pre-VLM from post-VLM scores in newer artifacts",
            "moment": f"an admitted frame is within pHash distance {MOMENT_HAMMING} of the delivered one",
            "known_bias": "holdout shows were already used to report the Gallery ranking",
        },
        **{s: summarize([r for r in rows if r["split"] == s]) for s in ("dev", "holdout")},
        "per_show": rows,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("dev", "holdout")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
