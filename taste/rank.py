#!/usr/bin/env python3
"""Rank one show by the taste learned from every earlier delivered show.

    python -m taste.rank --archive /path/to/Livehouse_Archive --show 2026-12-05

Writes ``Previews/runtime/taste_scores.json``; the Gallery's 我的口味 sort then uses it.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np

from taste.embed import show_embeddings
from taste.labels import load_show, load_shows
from taste.model import TasteModel, show_features
from taste.replay import CACHE, MIN_HISTORY
from taste.scores import write_taste_scores


def rank_show(archive: Path, key: str, cache: Path = CACHE) -> Path:
    target = load_show(archive / key)
    if not target.frames:
        raise SystemExit(f"no DSC*.jpg previews in {target.previews_dir}")
    history = [s for s in load_shows(archive) if s.date < target.date]
    if len(history) < MIN_HISTORY:
        raise SystemExit(f"need {MIN_HISTORY} earlier delivered shows, found {len(history)}")
    model = TasteModel()
    for show in history:
        x = show_features(show, show_embeddings(show, cache))
        model.update(show.key, x, np.array([f in show.delivered for f in show.frames]))
    raw = model.score(show_features(target, show_embeddings(target, cache)))
    scores = {stem: round(float(v), 6) for stem, v in zip(target.frames, raw)}
    return write_taste_scores(target.previews_dir, scores, learned_from=model.shows)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--archive", type=Path, required=True)
    ap.add_argument("--show", required=True, help="show folder name inside the archive")
    args = ap.parse_args()
    print(rank_show(args.archive, args.show))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
