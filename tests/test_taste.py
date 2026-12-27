"""Taste ranker: label mining, feature safety, additive learning, replay and Gallery sort."""
import json

import numpy as np
import pytest

from services.processor.pipeline_image_ops import apply_stage3_candidates_gating
from services.result_service import load_gallery_page
from taste import embed as embed_mod
from taste import replay as replay_mod
from taste.admission import taste_priority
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
    assert show.scores["DSC00003"] == {"overall": 70.0, "heuristic": None, "laplacian": 5.0}


def test_scores_split_gallery_order_from_pre_vlm_heuristic(tmp_path):
    rows = [
        {"file": "DSC00001.jpg", "overall_score": 0, "score_status": "unscored", "candidate_priority": 88.0},
        {"file": "DSC00002.jpg", "overall_score": 0, "score_status": "rejected", "candidate_priority": 95.0},
        {"file": "DSC00003.jpg", "overall_score": 50, "score_status": "scored", "score_source": "vlm_fast"},
        {"file": "DSC00004.jpg", "overall_score": 0, "score_status": "unscored", "candidate_priority": 60.0},
    ]
    stems = [r["file"][:8] for r in rows]
    show_dir = _write_show(tmp_path, "2026-01-01", frames=stems, exported=[], rows=rows)
    staged = show_dir / "Previews" / ".luma_pipeline_staged"
    staged.mkdir()
    (staged / "eligible_after_stage2.jsonl").write_text(
        json.dumps({"file_name": "DSC00003.jpg", "tech_score": 100, "fast_score": 50}) + "\n"
    )
    scores = load_show(show_dir).scores
    assert [scores[s]["heuristic"] for s in stems] == [88.0, 95.0, 80.0, 60.0]
    by_overall = sorted(stems, key=lambda s: scores[s]["overall"], reverse=True)
    assert by_overall == ["DSC00003", "DSC00001", "DSC00004", "DSC00002"]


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


def _stage2_rows(n=100):
    return [
        {
            "file_name": f"DSC{i:05d}.jpg", "tech_score": 90 - i / 10, "fast_score": 80,
            "phash": 0, "debug_info": {"laplacian_var": 100.0},
        }
        for i in range(n)
    ]


def _gating_config(model_path, **taste):
    selection = {
        "budget_ratio": 0.2, "min_candidates": 0, "group_budget_ratio": 0,
        "taste": {"enabled": True, "model_path": str(model_path), **taste},
    }
    return {"processing": {"stage3_gating": {"strategy": "coverage_budget", "candidate_selection": selection}}}


def test_priority_reorders_only_the_quality_lane_within_the_same_budget():
    rows, config = _stage2_rows(), _gating_config("unused")
    base, _, base_diag = apply_stage3_candidates_gating(rows, config=config)
    liked = {r["file_name"]: float(i) for i, r in enumerate(rows)}  # the reverse of the heuristic
    kept, skipped, diag = apply_stage3_candidates_gating(rows, config=config, priority=liked)
    assert len(kept) == len(base) == 20 and len(skipped) == 80
    assert diag["lane_quotas"] == base_diag["lane_quotas"]
    assert (base_diag["quality_ranker"], diag["quality_ranker"]) == ("heuristic", "taste")
    names = {r["file_name"] for r in kept}
    assert {r["file_name"] for r in rows[-16:]} <= names  # quality lane = 80% of 20

    partial = {rows[0]["file_name"]: 1.0}  # incomplete scores must not half-rank a show
    kept, _, diag = apply_stage3_candidates_gating(rows, config=config, priority=partial)
    assert kept == base and diag["quality_ranker"] == "heuristic"


def test_taste_priority_scores_rows_and_falls_back_on_any_failure(tmp_path, monkeypatch):
    emb, delivered = _synthetic(1, n=100)
    model = TasteModel()
    model.update("2026-01-01", features(emb, np.full(100, np.nan), np.full(100, np.nan)), delivered)
    path = tmp_path / "model.npz"
    rows, config = _stage2_rows(), _gating_config(path)
    assert taste_priority(rows, tmp_path, config) is None  # not trained yet
    model.save(path)

    seen = []

    def encode(paths):
        seen.extend(p.name for p in paths)
        return emb

    monkeypatch.setattr(embed_mod, "encode_isolated", encode)
    scores = taste_priority(rows[::-1], tmp_path, config)
    assert seen == [r["file_name"] for r in rows]  # capture order, whatever order rows arrive in
    top = sorted(scores, key=scores.get, reverse=True)[:20]
    assert len({int(n[3:8]) for n in top} & set(np.flatnonzero(delivered))) >= 15

    assert taste_priority(rows, tmp_path, _gating_config(path, enabled=False)) is None
    config["processing"]["score_all_images"] = True
    assert taste_priority(rows, tmp_path, config) is None

    def broken(paths):
        raise RuntimeError("no GPU")

    monkeypatch.setattr(embed_mod, "encode_isolated", broken)
    assert taste_priority(rows, tmp_path, _gating_config(path)) is None
