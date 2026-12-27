"""Stage3 batches end to end against a scripted VLM: strategies, retries, failures, caching."""
from __future__ import annotations

import json
from concurrent.futures import Future
from pathlib import Path

import pytest

pytest.importorskip("imagehash")

from services.cache.stage3_cache import Stage3PHashCache
from services.processor.stages import deep_analysis
from services.processor.stages.deep_analysis import analyze_stage3_fast, analyze_with_dimensions
from services.processor.stages.stage3_batch import (
    Stage3Batch,
    Stage3Task,
    early_exit_ratio,
    run_stage3_fast_first,
    run_stage3_full_only,
)
from utils.stage3_dimensions import STAGE3_DIM_KEYS

HARD_ERROR = {"status": "error", "error": "bad request"}
SOFT_ERROR = {"status": "error", "error": "queue wait exceeded"}


def _ok(payload) -> dict:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return {"status": "success", "text": text, "metadata": {"queue_wait_sec": 0.01, "eval_count": 5}}


def _fast(score: float) -> dict:
    return _ok({"score": score, "verdict": "ok", "tags": []})


FULL = _ok({**{k: 6 for k in STAGE3_DIM_KEYS}, "tags": [], "comments": {}})


class ScriptedClient:
    """Answers by ``(file name, "fast"|"full")``; the last scripted answer repeats."""

    def __init__(self, script: dict | None = None) -> None:
        self.script = {k: list(v) for k, v in (script or {}).items()}
        self.calls: list[tuple[str, str, int]] = []

    def predict(self, image_path, prompt, *, priority=0, **_kwargs):
        key = (Path(image_path).name, "fast" if "verdict" in prompt else "full")
        self.calls.append((*key, priority))
        answers = self.script.get(key) or [_fast(50) if key[1] == "fast" else FULL]
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def predict_future(self, *args, **kwargs):
        future: Future[dict] = Future()
        future.set_result(self.predict(*args, **kwargs))
        return future


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    monkeypatch.setattr(deep_analysis.time, "sleep", lambda _s: None)


def _config(top_k: int = 5) -> dict:
    return {
        "evaluation": {"technical_weight": 0.3, "ai_weight": 0.7},
        "stage3": {"full_analysis_top_k": top_k},
        "processing": {},
    }


def _batch(tmp_path: Path, client: ScriptedClient, names: list[str], *, top_k: int = 5, cache=None):
    rows: dict[str, dict] = {}
    tasks = []
    for i, name in enumerate(names, start=1):
        path = tmp_path / name
        path.write_bytes(name.encode())
        tasks.append(Stage3Task(i, len(names), name, str(path), 50.0, {}))
    batch = Stage3Batch(
        client=client,
        config=_config(top_k),
        append_audit_line=lambda path, row: rows.__setitem__(Path(path).name, row),
        log_context={"provider": "mock", "model": "mock"},
        cache=cache,
    )
    return batch, tasks, rows


def test_fast_first_sends_only_the_best_frames_to_the_full_pass(tmp_path):
    client = ScriptedClient({("a.jpg", "fast"): [_fast(90)], ("b.jpg", "fast"): [_fast(95)]})
    batch, tasks, rows = _batch(tmp_path, client, ["a.jpg", "b.jpg", "c.jpg"], top_k=1)
    stats = run_stage3_fast_first(batch, tasks)
    assert [c for c in client.calls if c[1] == "full"] == [("b.jpg", "full", 2)]
    # Queue priority is the Stage2 rank: the best frame is served first.
    assert [c[2] for c in client.calls if c[1] == "fast"] == [1, 2, 3]
    assert stats["processed"] == len(rows) == 3
    assert (stats["stage3_fast_only_count"], stats["stage3_full_count"]) == (2, 1)
    assert early_exit_ratio(stats) == pytest.approx(2 / 3)
    assert (stats["stage3_calls_fast"], stats["stage3_calls_full"]) == (3, 1)


def test_fast_first_failures_are_audited_as_retryable(tmp_path):
    client = ScriptedClient(
        {("a.jpg", "fast"): [HARD_ERROR], ("b.jpg", "fast"): [_fast(90)], ("b.jpg", "full"): [HARD_ERROR]}
    )
    batch, tasks, rows = _batch(tmp_path, client, ["a.jpg", "b.jpg"])
    stats = run_stage3_fast_first(batch, tasks)
    assert "vlm_error" in rows["a.jpg"]["tags"]
    assert rows["b.jpg"]["score_source"] == "vlm_fast"  # full failure keeps the fast score
    assert (stats["processed"], stats["vlm_fallback"]) == (2, 2)


def test_fast_first_second_run_is_served_from_cache(tmp_path):
    client, cache = ScriptedClient({("a.jpg", "fast"): [_fast(90)]}), Stage3PHashCache()
    batch, tasks, rows = _batch(tmp_path, client, ["a.jpg"], cache=cache)
    run_stage3_fast_first(batch, tasks)
    first, calls = rows["a.jpg"], len(client.calls)
    stats = run_stage3_fast_first(batch, tasks)
    assert len(client.calls) == calls
    assert rows["a.jpg"]["score"] == first["score"]
    assert stats["processed"] == 1


def test_full_only_counts_scored_failed_and_crashed_images(tmp_path, monkeypatch):
    client = ScriptedClient({("b.jpg", "full"): [HARD_ERROR]})
    batch, tasks, rows = _batch(tmp_path, client, ["a.jpg", "b.jpg"])
    stats, errors = run_stage3_full_only(batch, tasks, max_workers=2)
    assert (stats["processed"], stats["vlm_fallback"], errors) == (2, 1, [])
    assert rows["a.jpg"]["score_source"] == "vlm_full"

    def crash(*_args, **_kwargs):
        raise RuntimeError("kaput")

    monkeypatch.setattr("services.processor.stages.stage3_batch.analyze_with_dimensions", crash)
    stats, errors = run_stage3_full_only(batch, tasks[:1], max_workers=1)
    assert (stats["processed"], stats["failed"], errors) == (0, 1, ["a.jpg: kaput"])
    assert rows["a.jpg"]["tags"] == ["pipeline_error"]


@pytest.mark.parametrize(
    ("analyze", "kind", "good"),
    [(analyze_stage3_fast, "fast", _fast(70)), (analyze_with_dimensions, "full", FULL)],
)
@pytest.mark.parametrize(
    ("answers", "calls", "outcome"),
    [
        (["good"], 1, "success"),
        ([SOFT_ERROR, "good"], 2, "success"),
        ([SOFT_ERROR], 3, "vlm_error"),
        ([HARD_ERROR], 1, "vlm_error"),
        ([_ok("not json"), "good"], 2, "success"),
        ([_ok("not json")], 2, "fallback_defaults"),
        ([ValueError("boom")], 1, "exception"),
    ],
)
def test_one_image_retry_policy(analyze, kind, good, answers, calls, outcome):
    client = ScriptedClient({("a.jpg", kind): [good if a == "good" else a for a in answers]})
    result = analyze(client, _config(), "a.jpg")
    assert len(client.calls) == calls
    assert result["stage3_meta"]["outcome"] == outcome
    assert result["error"] is (outcome != "success")
