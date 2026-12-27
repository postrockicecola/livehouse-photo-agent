#!/usr/bin/env python3
"""Learn from every delivered show and save the model Stage3 admission uses.

    python -m taste.train --archive /path/to/Livehouse_Archive

Run it again after exporting a show. Only shows without cached embeddings are encoded.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np

from taste.embed import show_embeddings
from taste.labels import Show, load_shows
from taste.model import TasteModel, show_features

CACHE = Path(".runtime/taste")


def fit(shows: list[Show], score: str, cache: Path = CACHE) -> TasteModel:
    model = TasteModel()
    for show in shows:
        x = show_features(show, show_embeddings(show, cache), score)
        model.update(show.key, x, np.array([f in show.delivered for f in show.frames]))
    return model


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--archive", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=CACHE / "model.npz")
    args = ap.parse_args()
    model = fit(load_shows(args.archive), "heuristic")
    if not model.shows:
        raise SystemExit(f"no delivered shows found in {args.archive}")
    model.save(args.out)
    print(f"learned {len(model.shows)} shows, latest {model.shows[-1]} -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
