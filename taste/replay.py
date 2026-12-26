#!/usr/bin/env python3
"""Walk-forward replay: for each show, learn from every earlier show, then rank this one.

    python -m taste.replay --archive /path/to/Livehouse_Archive --out reports/taste/replay.json

Hyperparameters were chosen on shows before HOLDOUT_FROM. Shows after it are the reported result.
"""
from __future__ import annotations

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from itertools import groupby
from pathlib import Path

import numpy as np

from taste.embed import show_embeddings
from taste.labels import Show, load_shows
from taste.model import FEATURE_VERSION, RIDGE, TasteModel, column, show_features

HOLDOUT_FROM = "2026-08-01"
MIN_HISTORY = 5
BUDGETS = (0.1, 0.2, 0.3)
FOLDED_BUDGETS = (0.05, 0.1, 0.2)
CACHE = Path(".runtime/taste")


def hits_at(scores: np.ndarray, delivered: np.ndarray, k: int) -> float:
    """Expected delivered frames in the top ``k``, breaking score ties at random."""
    if k <= 0:
        return 0.0
    cutoff = np.sort(scores)[::-1][k - 1]
    above, tied = scores > cutoff, scores == cutoff
    return float(delivered[above].sum() + delivered[tied].sum() * (k - above.sum()) / tied.sum())


def recall_at(scores: np.ndarray, delivered: np.ndarray, budget: float) -> float:
    return hits_at(scores, delivered, int(np.ceil(budget * len(scores)))) / delivered.sum()


def _before_vlm(show: Show) -> Show:
    """The show as admission sees it: a frame's VLM score must not help choose it for the VLM."""
    return replace(show, scores={k: v for k, v in show.scores.items() if k not in show.vlm_seen})


def _evaluate(show: Show, taste: np.ndarray, admission: np.ndarray, history: int) -> dict:
    y = np.array([f in show.delivered for f in show.frames])
    rankers = {
        "sharpness": np.nan_to_num(column(show, "laplacian"), nan=-1.0),
        "pipeline": np.nan_to_num(column(show, "overall"), nan=-1.0),
        "taste": taste,
    }
    calls = len(show.vlm_seen)
    return {
        "show": show.date,
        "split": "holdout" if show.date >= HOLDOUT_FROM else "dev",
        "history_shows": history,
        "frames": len(y),
        "delivered": int(y.sum()),
        "recall": {
            name: {str(b): round(recall_at(s, y, b), 4) for b in BUDGETS}
            for name, s in rankers.items()
        },
        "vlm": {
            "calls": calls,
            "delivered_seen_actual": len(show.vlm_seen & show.delivered),
            "delivered_seen_if_taste_chose": round(hits_at(admission, y, calls), 2),
        },
    }


def folded_view(rows: list[dict], taste: dict[str, float], delivered: set[str], n: int) -> dict:
    """Recall in the Gallery's default view, which shows one frame per burst.

    ``exact`` counts the delivered frame itself. It favours the pipeline by construction: the
    photographer mostly saw, and so exported, the frame the pipeline chose to represent a burst.
    ``moment`` counts a burst as found when any shown frame is a near-duplicate of the delivered one.
    ``taste`` is what the product ships: pipeline picks the representative, taste orders the bursts.
    """
    from engine.operators.stage2_prefilter import hamming_64
    from services.gallery_dedupe import (
        apply_gallery_view_dedupe,
        gallery_view_dedupe_settings,
        row_phash_int,
    )
    from utils.config_loader import ConfigLoader

    settings = gallery_view_dedupe_settings(ConfigLoader.load())
    stems = [Path(str(r.get("file") or r.get("path"))).stem for r in rows]
    phash = {s: row_phash_int(r) for s, r in zip(stems, rows)}
    shown = [stems[i] for i in apply_gallery_view_dedupe(rows, "overall", settings=settings)[0]]
    views = {
        "pipeline": shown,
        "taste": sorted(shown, key=lambda s: taste.get(s, float("-inf")), reverse=True),
    }

    def found(stem: str, top: set[str]) -> bool:
        mine = phash.get(stem)
        return stem in top or bool(
            mine
            and any(phash[t] and hamming_64(mine, phash[t]) <= settings["max_hamming"] for t in top)
        )

    out: dict = {}
    for name, order in views.items():
        exact, moment = {}, {}
        for budget in FOLDED_BUDGETS:
            top = set(order[: int(np.ceil(budget * n))])
            exact[str(budget)] = round(len(top & delivered) / len(delivered), 4)
            moment[str(budget)] = round(sum(found(s, top) for s in delivered) / len(delivered), 4)
        out[name] = {"exact": exact, "moment": moment}
    return out


def _paired_gain(taste: list[float], pipeline: list[float], *, seed: int = 0) -> dict:
    """Taste minus pipeline, bootstrapped over shows (frames in a show are not independent)."""
    diff = np.array(taste) - np.array(pipeline)
    draws = np.random.default_rng(seed).choice(diff, (10_000, len(diff))).mean(axis=1)
    low, high = np.percentile(draws, [2.5, 97.5])
    return {
        "mean": round(float(diff.mean()), 4),
        "ci95": [round(float(low), 4), round(float(high), 4)],
        "shows_improved": int((diff > 0).sum()),
    }


def summarize(rows: list[dict]) -> dict:
    vlm = [r["vlm"] for r in rows]
    frames, delivered = sum(r["frames"] for r in rows), sum(r["delivered"] for r in rows)
    return {
        "shows": len(rows),
        "frames": frames,
        "delivered": delivered,
        "mean_recall": {
            name: {
                str(b): round(float(np.mean([r["recall"][name][str(b)] for r in rows])), 4)
                for b in BUDGETS
            }
            for name in ("sharpness", "pipeline", "taste")
        },
        "taste_minus_pipeline": {
            str(b): _paired_gain(*([r["recall"][n][str(b)] for r in rows] for n in ("taste", "pipeline")))
            for b in BUDGETS
        },
        "folded_gallery": {
            kind: {
                str(b): {
                    **{
                        n: round(float(np.mean([r["folded"][n][kind][str(b)] for r in rows])), 4)
                        for n in ("pipeline", "taste")
                    },
                    "taste_minus_pipeline": _paired_gain(
                        *([r["folded"][n][kind][str(b)] for r in rows] for n in ("taste", "pipeline"))
                    ),
                }
                for b in FOLDED_BUDGETS
            }
            for kind in ("moment", "exact")
        },
        "vlm_admission": {
            "calls": sum(v["calls"] for v in vlm),
            "share_of_frames": round(sum(v["calls"] for v in vlm) / frames, 4),
            "delivered_seen_actual": sum(v["delivered_seen_actual"] for v in vlm),
            "delivered_seen_if_taste_chose": round(
                sum(v["delivered_seen_if_taste_chose"] for v in vlm), 1
            ),
        },
    }


def replay(shows: list[Show], cache: Path = CACHE) -> tuple[list[dict], TasteModel]:
    model, rows, folds = TasteModel(), [], []
    # Rank a whole date before learning from it: same-day shows are exported together later.
    for _, same_day in groupby(shows, key=lambda s: s.date):
        learned = []
        for show in same_day:
            emb = show_embeddings(show, cache)
            x = show_features(show, emb)
            # Never analyzed -> no baseline to compare with; still valid training data.
            if len(model.shows) >= MIN_HISTORY and show.scores:
                admission = model.score(show_features(_before_vlm(show), emb))
                taste = model.score(x)
                rows.append(_evaluate(show, taste, admission, len(model.shows)))
                by_stem = dict(zip(show.frames, map(float, taste)))
                folds.append((show.rows, by_stem, show.delivered, len(show.frames)))
            learned.append((show.key, x, np.array([f in show.delivered for f in show.frames])))
        for item in learned:
            model.update(*item)
    if folds:
        with ProcessPoolExecutor(min(4, len(folds))) as pool:
            for row, folded in zip(rows, pool.map(folded_view, *zip(*folds))):
                row["folded"] = folded
    return rows, model


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--archive", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=Path("reports/taste/replay.json"))
    ap.add_argument("--model-out", type=Path, default=CACHE / "model.npz")
    args = ap.parse_args()

    shows = load_shows(args.archive)
    rows, model = replay(shows)
    model.save(args.model_out)
    report = {
        "schema_version": "taste_replay.v1",
        "protocol": {
            "split": "walk-forward by capture date; train on strictly earlier dates",
            "holdout_from": HOLDOUT_FROM,
            "features": FEATURE_VERSION,
            "ridge": RIDGE,
            "label": "frame appears in the show's exported_images",
            "known_bias": "exports were picked in a gallery sorted by the pipeline score, "
            "which favours the pipeline baseline",
            "folded_gallery_note": "metric added after the first holdout run showed that ordering "
            "bursts and representatives by taste lost to the pipeline (-5.9pp exact recall at 20%). "
            "The shipped split was then chosen on dev shows and run on holdout once",
        },
        "dataset": {
            "shows": len(shows),
            "frames": sum(len(s.frames) for s in shows),
            "delivered": sum(len(s.delivered) for s in shows),
        },
        **{
            split: summarize([r for r in rows if r["split"] == split])
            for split in ("dev", "holdout")
        },
        "per_show": rows,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("dataset", "dev", "holdout")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
