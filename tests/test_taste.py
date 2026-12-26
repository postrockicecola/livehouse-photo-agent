"""Taste ranker: label mining, feature safety, additive learning, replay and Gallery sort."""
import json

import numpy as np
import pytest

from services.result_service import load_gallery_page
from taste import replay as replay_mod
from taste.labels import Show, load_show
from taste.model import EMBED_DIM, N_FEATURES, TasteModel, features
from taste.replay import hits_at, recall_at, replay
from taste.scores import read_taste_scores, write_taste_scores


def _write_show(root, key, *, frames, exported, rows):
    previews = root / key / "Previews"
    previews.mkdir(parents=True)
    for stem in frames:
        (previews / f"{stem}.jpg").write_bytes(b"x")
    (previews / f"{frames[0]}_film_cold.jpg").write_bytes(b"x")
    out = root / key / "exported_images" / "export_1" / "jpeg"
    out.mkdir(parents=True)
    for stem in exported:
        (out / f"{stem}_film_cold.jpg").write_bytes(b"x")
    (out / "._DSC00099.jpg").write_bytes(b"x")
    (previews / "analysis_results.json").write_text(json.dumps(rows))
    return root / key


def test_labels_come_from_exports_and_separate_vlm_from_heuristics(tmp_path):
    stems = ["DSC00001", "DSC00002", "DSC00003"]
    rows = [
        {"file": "DSC00001.jpg", "overall_score": 90, "score_source": "heuristic", "dimensions": {"a": 1}},
        {"file": "DSC00002.jpg", "overall_score": 80, "score_source": "vlm_fast"},
        {"file": "DSC00003.jpg", "scores": {"overall": 70, "laplacian": 5}, "reason_bilingual": {"en": "x"}},
    ]
    show = load_show(_write_show(tmp_path, "2026-01-01", frames=stems, exported=["DSC00002"], rows=rows))
    assert show.frames == stems  # rendered variants are not frames
    assert show.delivered == {"DSC00002"}
    assert show.vlm_seen == {"DSC00002", "DSC00003"}
    assert show.scores["DSC00003"] == {"overall": 70.0, "laplacian": 5.0}


@pytest.mark.parametrize("n", [1, 2, 3, 12])
def test_features_are_finite_for_tiny_shows_and_missing_scores(n):
    emb = np.zeros((n, EMBED_DIM), dtype=np.float32)
    x = features(emb, np.full(n, np.nan), np.full(n, np.nan))
    assert x.shape == (n, N_FEATURES) and np.isfinite(x).all()


def _synthetic(seed, n=200):
    rng = np.random.default_rng(seed)
    emb = rng.normal(size=(n, EMBED_DIM))
    emb[:, 0] *= 6  # the one direction this photographer cares about
    emb /= np.linalg.norm(emb, axis=1, keepdims=True)
    y = np.zeros(n, bool)
    y[np.argsort(-emb[:, 0])[:20]] = True
    return emb.astype(np.float32), y


def test_learning_is_order_independent_and_survives_save(tmp_path):
    shows = {k: _synthetic(k) for k in range(4)}
    xs = {k: features(e, np.full(len(e), np.nan), np.full(len(e), np.nan)) for k, (e, _) in shows.items()}
    a, b = TasteModel(), TasteModel()
    for k in (0, 1, 2):
        a.update(str(k), xs[k], shows[k][1])
    for k in (2, 0, 1):
        b.update(str(k), xs[k], shows[k][1])
    np.testing.assert_allclose(a.weights(), b.weights(), atol=1e-9)
    a.save(tmp_path / "m.npz")
    loaded = TasteModel.load(tmp_path / "m.npz")
    np.testing.assert_allclose(loaded.score(xs[3]), a.score(xs[3]))
    assert recall_at(a.score(xs[3]), shows[3][1], 0.2) > 0.8
    with pytest.raises(ValueError, match="already learned"):
        a.update("0", xs[0], shows[0][1])


def test_ties_are_scored_as_random_choice():
    y = np.array([True, False, False, False])
    assert hits_at(np.zeros(4), y, 2) == pytest.approx(0.5)
    assert hits_at(np.zeros(4), y, 0) == 0.0


def test_replay_never_learns_from_the_same_date(tmp_path, monkeypatch):
    data = {}
    shows = []
    for i, key in enumerate(["2026-01-01", "2026-01-02", "2026-01-03-01", "2026-01-03-02"]):
        emb, y = _synthetic(i)
        frames = [f"DSC{j:05d}" for j in range(len(y))]
        data[key] = emb
        shows.append(
            Show(
                key, tmp_path, frames, {f for f, d in zip(frames, y) if d},
                scores={f: {"overall": 50.0, "laplacian": None} for f in frames},
                rows=[{"file": f"{f}.jpg", "overall_score": 50, "phash": 0} for f in frames],
            )
        )
    monkeypatch.setattr(replay_mod, "show_embeddings", lambda s, cache: data[s.key])
    monkeypatch.setattr(replay_mod, "MIN_HISTORY", 1)
    rows, model = replay(shows)
    assert [r["history_shows"] for r in rows] == [1, 2, 2]
    assert len(model.shows) == 4


def test_gallery_personalized_sort_uses_learned_scores(tmp_path):
    rows = [{"file": f"DSC0000{i}.jpg", "path": f"DSC0000{i}.jpg", "overall_score": 90 - i} for i in range(3)]
    (tmp_path / "analysis_results.json").write_text(json.dumps(rows))

    def order(sort):
        return [r["file"] for r in load_gallery_page(str(tmp_path), sort, 0, 10, dedupe=False)[0]]

    assert order("overall")[0] == "DSC00000.jpg"
    write_taste_scores(tmp_path, {"DSC00000": -1.0, "DSC00002": 0.5}, learned_from=["2026-01-01"])
    # DSC00001 was never ranked (added later): keep it, but last.
    assert order("personalized") == ["DSC00002.jpg", "DSC00000.jpg", "DSC00001.jpg"]
    assert order("overall")[0] == "DSC00000.jpg"


def test_folded_gallery_keeps_pipeline_representative_and_orders_bursts_by_taste(tmp_path):
    # Two bursts: 1+2 share a hash, 3 stands alone. Taste loves frame 2 and burst 1.
    specs = [("DSC00001", 80, 0b1), ("DSC00002", 60, 0b1), ("DSC00003", 90, (1 << 62) - 1)]
    rows = [{"file": f"{s}.jpg", "path": f"{s}.jpg", "overall_score": o, "phash": p} for s, o, p in specs]
    (tmp_path / "analysis_results.json").write_text(json.dumps(rows))
    taste = {"DSC00001": 0.4, "DSC00002": 0.9, "DSC00003": 0.1}
    write_taste_scores(tmp_path, taste, learned_from=["2026-01-01"])
    page = load_gallery_page(str(tmp_path), "personalized", 0, 10, dedupe=True)[0]
    assert [r["file"] for r in page] == ["DSC00001.jpg", "DSC00003.jpg"]

    out = replay_mod.folded_view(rows, taste, {"DSC00002"}, n=20)
    assert out["taste"]["moment"]["0.05"] == 1.0 and out["taste"]["exact"]["0.05"] == 0.0
    assert out["pipeline"]["moment"]["0.05"] == 0.0


def test_corrupt_scores_fall_back(tmp_path):
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime" / "taste_scores.json").write_text("[1]")
    assert read_taste_scores(tmp_path) is None
