"""Taste ranker: ridge classifier over CLIP, pipeline score and burst-relative features.

Each show contributes two additive statistics (a Gram matrix and a target vector), so learning
from a new export is one matrix addition plus one solve. No GPU and no replay of old photos.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from taste.labels import Show

EMBED_DIM = 512
BURST_WINDOW = 4  # neighbours on each side, in capture order
RIDGE = 0.03  # chosen on development shows (before 2026-08)
FEATURE_VERSION = "clip_vitb32+score+sharpness+burst.v1"
N_FEATURES = EMBED_DIM + 6


def _centered_rank(values: np.ndarray) -> np.ndarray:
    """Within-show average rank scaled to (-0.5, 0.5); missing values sit at 0."""
    out = np.zeros(len(values))
    ok = ~np.isnan(values)
    if ok.sum() > 1:
        _, inverse, counts = np.unique(values[ok], return_inverse=True, return_counts=True)
        ends = np.cumsum(counts)
        out[ok] = (ends - counts / 2)[inverse] / ok.sum() - 0.5
    return out


def _beats_neighbours(values: np.ndarray) -> np.ndarray:
    """Share of the burst window this frame strictly beats, centred on 0."""
    v = np.nan_to_num(values, nan=-1.0)
    wins, seen = np.zeros(len(v)), np.zeros(len(v))
    for off in range(1, min(BURST_WINDOW, len(v) - 1) + 1):
        wins[off:] += v[off:] > v[:-off]
        wins[:-off] += v[:-off] > v[off:]
        seen[off:] += 1
        seen[:-off] += 1
    return wins / np.maximum(seen, 1) - 0.5


def _burst_density(emb: np.ndarray) -> np.ndarray:
    """Mean similarity to the burst window: high when the shutter was held on one moment."""
    total, seen = np.zeros(len(emb)), np.zeros(len(emb))
    for off in range(1, min(BURST_WINDOW, len(emb) - 1) + 1):
        sim = np.einsum("ij,ij->i", emb[off:], emb[:-off])
        total[off:] += sim
        total[:-off] += sim
        seen[off:] += 1
        seen[:-off] += 1
    return total / np.maximum(seen, 1)


def column(show: Show, name: str) -> np.ndarray:
    raw = (show.scores.get(stem, {}).get(name) for stem in show.frames)
    return np.array([np.nan if v is None else v for v in raw], dtype=float)


def features(emb: np.ndarray, overall: np.ndarray, laplacian: np.ndarray) -> np.ndarray:
    """Rows must be in capture order: burst features compare each frame with its neighbours."""
    emb = emb.astype(np.float64)
    return np.column_stack(
        [
            emb,
            _centered_rank(overall),
            _centered_rank(laplacian),
            _beats_neighbours(overall),
            _beats_neighbours(laplacian),
            _centered_rank(_burst_density(emb)),
            np.ones(len(emb)),
        ]
    )


def show_features(show: Show, emb: np.ndarray, score: str = "overall") -> np.ndarray:
    """``score="overall"`` ranks an analyzed show; ``"heuristic"`` uses only pre-VLM signals."""
    return features(emb, column(show, score), column(show, "laplacian"))


@dataclass
class TasteModel:
    gram: np.ndarray = field(default_factory=lambda: np.zeros((N_FEATURES, N_FEATURES)))
    target: np.ndarray = field(default_factory=lambda: np.zeros(N_FEATURES))
    shows: list[str] = field(default_factory=list)

    def update(self, key: str, x: np.ndarray, delivered: np.ndarray) -> None:
        """Fold in one show. Each show, and each class within it, carries equal weight."""
        if key in self.shows:
            raise ValueError(f"show already learned: {key}")
        y = delivered.astype(bool)
        if not y.any() or y.all():
            raise ValueError(f"show needs delivered and undelivered frames: {key}")
        w = np.where(y, 1 / y.sum(), 1 / (~y).sum())
        self.gram += (x * w[:, None]).T @ x
        self.target += x.T @ (w * np.where(y, 1.0, -1.0))
        self.shows.append(key)

    def weights(self) -> np.ndarray:
        if not self.shows:
            raise ValueError("taste model has not learned any show")
        n = len(self.shows)
        return np.linalg.solve(self.gram / n + RIDGE * np.eye(N_FEATURES), self.target / n)

    def score(self, x: np.ndarray) -> np.ndarray:
        return x @ self.weights()

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez(
            path,
            version=FEATURE_VERSION,
            gram=self.gram,
            target=self.target,
            shows=np.array(self.shows),
        )

    @classmethod
    def load(cls, path: Path) -> "TasteModel":
        with np.load(path) as data:
            if str(data["version"]) != FEATURE_VERSION:
                raise ValueError(f"taste model {path} was built with {data['version']}")
            return cls(data["gram"], data["target"], data["shows"].tolist())
