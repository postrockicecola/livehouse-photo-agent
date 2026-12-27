"""Stage 3 for a batch: which images get which pass, and what is recorded for each.

- :func:`run_stage3_fast_first` — fast pass on everything, full rubric for the best few.
- :func:`run_stage3_full_only` — full rubric on everything (evaluation runs).

Both take the same arguments and return the batch counters.
"""
from __future__ import annotations

import copy
import logging
import time
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, NamedTuple, Sequence

from engine.operators.stage2_prefilter import drop_near_duplicates, phash_dedup_settings
from infra.metrics import record_stage3_early_exit_counts
from services.cache.stage3_cache import Stage3PHashCache
from services.processor.pipeline_image_ops import (
    fake_result_stage3_vlm_fallback,
    finalize_stage3_dual_result,
    merge_vlm_and_technical_scores,
)
from services.processor.pipeline_log_display import (
    build_early_reject_log_lines,
    log_stage3_image_block,
    pipeline_logs_compact,
    stage3_fallback_flag,
)
from services.processor.stages.deep_analysis import (
    analyze_stage3_fast,
    analyze_with_dimensions,
    blur_effective,
    cached_stage3_result,
    stage3_cache_key,
)
from services.processor.stages.stage3_inference import (
    Stage3InferenceClient,
    inference_call_kwargs,
    queue_observability,
)
from services.processor.stages.stage3_prompt_builder import (
    build_stage3_fast_prompt,
    build_stage3_prompt,
    stage3_analysis_mode,
)
from services.processor.stages.stage3_tokens import accumulate_stage3_token_usage
from utils.logging_context import make_log_extra
from utils.pipeline_tracing import (
    PipelineTraceSession,
    emit_stage3_partial_trace,
    flush_image_trace,
    make_image_trace_id,
    merge_inference_trace_attrs,
)
from utils.stage3_result import apply_blended_score_to_stage3_result

logger = logging.getLogger(__name__)

_PROBLEM_OUTCOMES = {"vlm_error", "parse_failed", "fallback_defaults", "degraded_inference"}


class Stage3Task(NamedTuple):
    """One candidate; ``index`` is its 1-based Stage2 rank and doubles as the VLM queue priority."""

    index: int
    total: int
    file_name: str
    file_path: str
    tech_score: float
    debug_info: Dict[str, Any]

    @property
    def progress(self) -> str:
        return f"{self.index}/{self.total}"


@dataclass
class Stage3Batch:
    """Everything the images of one Stage3 run share."""

    client: Stage3InferenceClient
    config: Dict[str, Any]
    append_audit_line: Callable[[str, Dict[str, Any]], None]
    log_context: Dict[str, Any]
    cache: Stage3PHashCache | None = None
    trace_session: PipelineTraceSession | None = None

    def trace_attrs(self, file_name: str, extra: Mapping[str, Any] | None = None) -> tuple[str, Dict[str, Any]]:
        """``(image_trace_id, request metadata)`` for one image."""
        job_trace_id = str(self.log_context.get("trace_id") or "")
        image_trace_id = make_image_trace_id(job_trace_id or "job", file_name)
        return image_trace_id, merge_inference_trace_attrs(
            dict(extra or {}),
            image_trace_id=image_trace_id,
            job_trace_id=job_trace_id,
            file_name=file_name,
        )

    def record_unscored(self, task: Stage3Task, reason: Any) -> None:
        """Audit and log an image the VLM could not score."""
        text = str(reason or "unknown")[:200]
        row = fake_result_stage3_vlm_fallback(
            tech_score=task.tech_score, reason_txt=text, debug_info=task.debug_info
        )
        self.append_audit_line(task.file_path, row)
        logger.warning(_reject_block(task, row, self.config, f"⚠️ Stage 3: {text}"))

    def record_scored(self, task: Stage3Task, row: Dict[str, Any]) -> None:
        self.append_audit_line(task.file_path, row)
        log_stage3_image_block(logger, task.file_name, row, task.progress, self.config)


def stage3_strategy_settings(config: Dict[str, Any]) -> Dict[str, Any]:
    raw = config.get("stage3") or {}
    return {
        "strategy": str(raw.get("strategy") or "fast_first").strip().lower(),
        "full_analysis_top_k": max(0, int(raw.get("full_analysis_top_k", 5) or 0)),
        "fast_num_predict": max(64, int(raw.get("fast_num_predict", 220) or 220)),
    }


def _is_degraded(result: Mapping[str, Any]) -> bool:
    return bool(result.get("inference_degraded")) or (
        (result.get("stage3_meta") or {}).get("outcome") == "degraded_inference"
    )


def _reject_block(task: Stage3Task, row: Dict[str, Any], config: Dict[str, Any], note: str) -> str:
    return "\n".join(
        build_early_reject_log_lines(task.file_name, row, progress=task.progress, config=config, route_note=note)
    )


def _log_latency(file_name: str, result: Mapping[str, Any], seconds: float) -> None:
    breakdown = (result.get("stage3_meta") or {}).get("latency_breakdown") or {}
    logger.info(
        "[Stage3] image=%s total=%.2fs queue_wait=%.2fs model_infer=%.2fs postprocess=%.2fs fallback=%s",
        file_name,
        seconds,
        *(float(breakdown.get(k) or 0) for k in ("queue_wait_sec", "model_infer_sec", "postprocess_sec")),
        stage3_fallback_flag(result),
    )


# --- which images deserve the full rubric -------------------------------------------


def should_run_full_after_fast(
    result_fast: Mapping[str, Any],
    *,
    debug_info: Mapping[str, Any] | None = None,
) -> bool:
    """
    After fast Stage3, decide whether dimensional full inference is worth the cost.

    Uses fast dict shape from :func:`analyze_stage3_fast` (score, tags, optional dimensions).
    Stage1/Stage2 ``debug_info`` (ambiguous_tags, motion/haze cues) also unlocks full rubric
    so intentional blur / backlight / no-face atmosphere frames are not stuck on fast-only.
    """
    score = float(result_fast.get("score") or result_fast.get("fast_ai_score") or 0.0)
    tags = list(result_fast.get("tags") or [])
    outcome = str(result_fast.get("outcome") or "").strip().lower()
    if outcome == "fallback_defaults" or bool(result_fast.get("used_fallback_defaults")):
        return False
    tags_l = [str(t).lower() for t in tags]
    if "unparsed" in tags_l:
        return False

    if score >= 85:
        return True

    if any("moment" in t for t in tags_l) or any("emotion" in t for t in tags_l):
        return True

    dims = result_fast.get("dimensions") or {}
    comp = float(
        dims.get("composition")
        or dims.get("composition_framing")
        or 0
    )
    if comp >= 8:
        return True

    if isinstance(debug_info, Mapping):
        amb = debug_info.get("ambiguous_tags") or []
        if isinstance(amb, (list, tuple)) and any(str(t).strip() for t in amb):
            return True
        bt = str(debug_info.get("blur_type") or "")
        if bt in ("artistic_motion_blur", "motion_blur"):
            return True
        try:
            contrast = float(debug_info.get("contrast") or 99.0)
            edges = float(debug_info.get("edge_ratio") or 1.0)
        except (TypeError, ValueError):
            contrast, edges = 99.0, 1.0
        if contrast < 12.0 and edges < 0.006:
            return True

    return False


def pick_full_inference_targets(
    tasks: Sequence[Stage3Task],
    fast_results: Mapping[str, Mapping[str, Any]],
    *,
    max_full: int,
    config: Mapping[str, Any],
) -> set[str]:
    """
    File names that get the full pass: those passing :func:`should_run_full_after_fast`,
    best fast score first, near-duplicates (pHash) skipped, at most ``max_full``.
    """
    if max_full <= 0:
        return set()
    qualifying = [
        t
        for t in tasks
        if not fast_results[t.file_name].get("error")
        and should_run_full_after_fast(fast_results[t.file_name], debug_info=t.debug_info)
    ]
    qualifying.sort(key=lambda t: (-float(fast_results[t.file_name].get("fast_ai_score") or 0.0), t.file_name))

    kept = drop_near_duplicates(
        qualifying,
        lambda t: int(t.debug_info.get("phash", 0) or 0),
        max_hamming=int(phash_dedup_settings(config).get("max_hamming", 10) or 10),
    )
    logger.info(
        "topk_dedup before_dedup=%s after_dedup=%s removed_count=%s",
        len(qualifying),
        len(kept),
        len(qualifying) - len(kept),
    )
    return {t.file_name for t in kept[:max_full]}


# --- fast-first ---------------------------------------------------------------------


def run_stage3_fast_first(batch: Stage3Batch, tasks: Sequence[Stage3Task]) -> Counter[str]:
    """
    Fast pass on every image, then the full rubric on the few worth it
    (``stage3.full_analysis_top_k``). Cached images skip the VLM entirely.
    """
    settings = stage3_strategy_settings(batch.config)
    stats: Counter[str] = Counter()
    pending = [t for t in tasks if not _serve_from_cache(batch, t, stats)]
    if not pending:
        return stats

    fast = _infer_batch(batch, pending, stats, mode="fast", fast_num_predict=settings["fast_num_predict"])
    pending.sort(key=lambda t: t.file_name)
    targets = pick_full_inference_targets(
        pending, fast, max_full=settings["full_analysis_top_k"], config=batch.config
    )
    stats["stage3_full_count"] = len(targets)
    stats["stage3_fast_only_count"] = sum(
        1 for t in pending if t.file_name not in targets and not fast[t.file_name].get("error")
    )
    _log_early_exit(batch.config, stats, targets, len(pending))

    full: Dict[str, Dict[str, Any]] = {}
    if targets:
        full = _infer_batch(batch, [t for t in pending if t.file_name in targets], stats, mode="full")

    for task in pending:
        _record_fast_first(batch, task, fast[task.file_name], full.get(task.file_name), stats)
    return stats


def _serve_from_cache(batch: Stage3Batch, task: Stage3Task, stats: Counter[str]) -> bool:
    started = time.perf_counter()
    hit = cached_stage3_result(batch.cache, batch.config, task.file_path, task.debug_info, mode="fast_first")
    if hit is None:
        return False
    _log_inference(batch, task, hit, time.perf_counter() - started)
    row = merge_vlm_and_technical_scores(batch.config, hit, task.tech_score, task.debug_info)
    batch.record_scored(task, row)
    stats["processed"] += 1
    stats["fallback_count"] += _is_degraded(hit)
    emit_stage3_partial_trace(
        batch.trace_session,
        task.file_name,
        segment="stage3_fast_first_cache",
        wall_start_mono=started,
        wall_end_mono=time.perf_counter(),
        stage3_result=row,
    )
    return True


def _infer_batch(
    batch: Stage3Batch,
    tasks: Sequence[Stage3Task],
    stats: Counter[str],
    *,
    mode: str,
    fast_num_predict: int = 0,
) -> Dict[str, Dict[str, Any]]:
    """Submit one pass for all ``tasks`` at once and analyze answers as they arrive."""
    started = time.perf_counter()
    idle_before = queue_observability(batch.client).get("idle_time")
    futures = {_submit(batch, t, mode=mode, fast_num_predict=fast_num_predict): t for t in tasks}
    _log_queue(batch.client, f"{mode}_after_submit")

    results: Dict[str, Dict[str, Any]] = {}
    queue_waits: List[float] = []
    for future in as_completed(futures):
        task = futures[future]
        t0 = time.perf_counter()
        response = future.result()
        metadata = response.get("metadata") or {}
        accumulate_stage3_token_usage(stats, metadata, mode=mode)
        if metadata.get("queue_wait_sec") is not None:
            queue_waits.append(float(metadata["queue_wait_sec"]))
        shared: Dict[str, Any] = {
            "queue_priority": task.index,
            "stage1_features": task.debug_info,
            "log_context": batch.log_context,
            "prefetched_primary_response": response,
        }
        if mode == "fast":
            result = analyze_stage3_fast(
                batch.client, batch.config, task.file_path, fast_num_predict=fast_num_predict, **shared
            )
        else:
            result = analyze_with_dimensions(
                batch.client, batch.config, task.file_path, stage3_cache=batch.cache, **shared
            )
        _log_inference(batch, task, result, time.perf_counter() - t0)
        results[task.file_name] = result
        emit_stage3_partial_trace(
            batch.trace_session,
            task.file_name,
            segment=f"stage3_fast_first_{mode}",
            wall_start_mono=t0,
            wall_end_mono=time.perf_counter(),
            stage3_result=result,
            raw_infer_response=response,
        )

    _log_batch_metrics(batch.client, mode, queue_waits, idle_before, time.perf_counter() - started)
    _log_queue(batch.client, f"{mode}_batch_done")
    return results


def _submit(
    batch: Stage3Batch, task: Stage3Task, *, mode: str, fast_num_predict: int
) -> Future[Dict[str, Any]]:
    build_prompt = build_stage3_fast_prompt if mode == "fast" else build_stage3_prompt
    prompt = build_prompt(
        blur_eff=blur_effective(task.debug_info),
        stage1_features=task.debug_info,
        analysis_mode=stage3_analysis_mode(batch.config),
    )
    image_trace_id, metadata = batch.trace_attrs(task.file_name)
    # FIXME: unlike retries, this first call does not carry stage3_inference_request_metadata,
    # so stage3.route_b thumbnail sizes and JSON mode are not applied to it.
    if mode == "fast":
        metadata["num_predict"] = fast_num_predict
    return batch.client.predict_future(
        task.file_path,
        prompt,
        **inference_call_kwargs(
            {**batch.log_context, "image_trace_id": image_trace_id}, metadata, priority=task.index
        ),
    )


def _record_fast_first(
    batch: Stage3Batch,
    task: Stage3Task,
    fast: Dict[str, Any],
    full: Dict[str, Any] | None,
    stats: Counter[str],
) -> None:
    stats["processed"] += 1
    if fast.get("error"):
        stats["vlm_fallback"] += 1
        batch.record_unscored(task, fast.get("reason"))
        return

    full_failed = full is not None and bool(full.get("error"))
    stats["vlm_fallback"] += full_failed
    row = finalize_stage3_dual_result(
        config=batch.config,
        tech_score=task.tech_score,
        debug_info=task.debug_info,
        fast_inner=fast,
        full_inner=full,
    )
    if batch.cache is not None and full is not None and not full_failed:
        # Store the unblended ranking score: cache hits blend exactly once, just
        # like fresh inference. Full-only and fast-first have separate keys.
        cached = copy.deepcopy(row)
        cached["score"] = float(fast["score"])
        apply_blended_score_to_stage3_result(cached, cached["score"])
        batch.cache.store_result(
            stage3_cache_key(batch.config, task.file_path, task.debug_info, mode="fast_first"), cached
        )
    stats["fallback_count"] += _is_degraded(row)
    batch.record_scored(task, row)


def _log_inference(batch: Stage3Batch, task: Stage3Task, result: Dict[str, Any], seconds: float) -> None:
    _log_latency(task.file_name, result, seconds)
    failed = bool(result.get("error"))
    logger.info(
        "inference end",
        extra=make_log_extra(
            **batch.log_context,
            status="DEGRADED" if _is_degraded(result) else "FAILED" if failed else "SUCCEEDED",
            latency_ms=int(seconds * 1000),
            error_code="INFERENCE_ERROR" if failed else None,
        ),
    )
    meta = result.get("stage3_meta") or {}
    if meta.get("outcome") in _PROBLEM_OUTCOMES:
        logger.warning(
            "inference retry/fallback signal",
            extra=make_log_extra(
                **batch.log_context, status=str(meta["outcome"]), latency_ms=meta.get("latency_ms")
            ),
        )


def _log_queue(client: Stage3InferenceClient, phase: str) -> None:
    snapshot = queue_observability(client)
    if snapshot:
        keys = ("queue_size", "active_workers", "idle_time", "max_inflight")
        logger.info(
            "stage3_inference_queue batch_phase=%s metrics=%s", phase, {k: snapshot.get(k) for k in keys}
        )


def _log_batch_metrics(
    client: Stage3InferenceClient, mode: str, queue_waits: List[float], idle_before: Any, wall_sec: float
) -> None:
    snapshot = queue_observability(client)
    max_inflight = int(snapshot.get("max_inflight") or 0) or None
    gpu_util = None
    if max_inflight and idle_before is not None:
        idle = float(snapshot.get("idle_time") or 0.0) - float(idle_before)
        gpu_util = max(0.0, min(1.0, 1.0 - idle / max(max_inflight * wall_sec, 1e-9)))
    logger.info(
        "stage3_inference_batch_metrics phase=%s avg_queue_wait_sec=%s gpu_util_estimate=%s "
        "wall_sec=%.3f max_inflight=%s",
        mode,
        sum(queue_waits) / len(queue_waits) if queue_waits else None,
        gpu_util,
        wall_sec,
        max_inflight,
    )


def early_exit_ratio(stats: Mapping[str, int]) -> float:
    fast_only, full = stats["stage3_fast_only_count"], stats["stage3_full_count"]
    return fast_only / max(1, fast_only + full)


def _log_early_exit(config: Dict[str, Any], stats: Counter[str], targets: set[str], batch_size: int) -> None:
    fast_only, full = stats["stage3_fast_only_count"], stats["stage3_full_count"]
    record_stage3_early_exit_counts(fast_only=fast_only, full=full)
    logger.info(
        "Stage3 early-exit: fast_only=%s full=%s early_exit_ratio=%s%% (batch=%s)",
        fast_only,
        full,
        int(round(100.0 * early_exit_ratio(stats))),
        batch_size,
    )
    if targets and not pipeline_logs_compact(config):
        logger.info(
            "Stage3 fast-first: full dimensional follow-up for %s/%s images (%s)",
            len(targets),
            batch_size,
            ", ".join(sorted(targets)[:24]) + ("..." if len(targets) > 24 else ""),
        )


# --- full-only ----------------------------------------------------------------------


def run_stage3_full_only(
    batch: Stage3Batch,
    tasks: Sequence[Stage3Task],
    *,
    max_workers: int,
    inference_extra_metadata: Mapping[str, Any] | None = None,
) -> tuple[Counter[str], List[str]]:
    """Full rubric on every image. Returns the counters and ``"file: error"`` for crashes."""
    stats: Counter[str] = Counter()
    errors: List[str] = []

    def score(task: Stage3Task) -> tuple[Counter[str], str | None]:
        return _score_full_only(batch, task, inference_extra_metadata)

    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(tasks)))) as pool:
        for counts, error in pool.map(score, tasks):
            stats.update(counts)
            if error:
                errors.append(error)
    return stats, errors


def _score_full_only(
    batch: Stage3Batch, task: Stage3Task, extra_metadata: Mapping[str, Any] | None
) -> tuple[Counter[str], str | None]:
    started = time.perf_counter()
    image_trace_id, metadata = batch.trace_attrs(task.file_name, extra_metadata)
    log_context = {**batch.log_context, "image_trace_id": image_trace_id}
    logger.info("stage3 inference start", extra=make_log_extra(**log_context, status="INFERENCING"))
    try:
        result = analyze_with_dimensions(
            batch.client,
            batch.config,
            task.file_path,
            queue_priority=task.index,
            stage1_features=task.debug_info,
            log_context=log_context,
            inference_extra_metadata=metadata,
            stage3_cache=batch.cache,
        )
    except Exception as exc:
        row = {
            "score": 0.0,
            "reason": str(exc),
            "tags": ["pipeline_error"],
            "dimensions": {},
            "weakness": type(exc).__name__,
            "debug_info": task.debug_info,
        }
        batch.append_audit_line(task.file_path, row)
        logger.error(_reject_block(task, row, batch.config, f"❌ pipeline_error: {type(exc).__name__}"))
        _trace_full_only(batch, task, started, {}, error=str(exc))
        return Counter(failed=1), f"{task.file_name}: {exc}"

    if result.get("error"):
        batch.record_unscored(task, result.get("reason"))
        _trace_full_only(batch, task, started, result)
        return Counter(processed=1, vlm_fallback=1), None

    row = merge_vlm_and_technical_scores(batch.config, result, task.tech_score, task.debug_info)
    _log_latency(task.file_name, row, float((row.get("stage3_meta") or {}).get("latency_ms") or 0) / 1000.0)
    batch.record_scored(task, row)
    _trace_full_only(batch, task, started, row)
    return Counter(processed=1, fallback_count=int(_is_degraded(result))), None


def _trace_full_only(
    batch: Stage3Batch, task: Stage3Task, started: float, result: Mapping[str, Any], *, error: str = ""
) -> None:
    session = batch.trace_session
    recorder = session.recorder(task.file_name) if session else None
    if recorder is None:
        return
    ended = time.perf_counter()
    recorder.add_span(
        "stage3",
        start_mono=started,
        end_mono=ended,
        attributes={"pipeline_error": bool(error), "error_tag": error[:120]},
    )
    meta = result.get("stage3_meta") or {}
    breakdown = meta.get("latency_breakdown") or {}
    parts = {
        k: float(breakdown.get(k) or 0.0) for k in ("queue_wait_sec", "model_infer_sec", "postprocess_sec")
    }
    if sum(parts.values()) > 1e-6:
        recorder.add_inference_subspans(parent_start_mono=started, parent_end_mono=ended, **parts)
    outcome = str(meta.get("outcome") or "")
    flush_image_trace(
        session,
        recorder,
        segment="stage3",
        inference_summary={
            **{k.replace("_sec", "_ms"): int(v * 1000) for k, v in parts.items()},
            "vlm_retry_count": int(meta.get("attempt") or 0),
            "router_fallback": bool(result.get("inference_degraded")),
            "cache_hit": outcome == "cache_hit",
            "stage3_outcome": outcome,
        },
    )
