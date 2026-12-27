"""Stage 3 for one image: ask the VLM, recover what can be recovered, return one scored row.

Two passes share the same skeleton (:class:`_Stage3Pass`):

- :func:`analyze_stage3_fast` — a single 0–100 score, a verdict and tags; ranks every candidate.
- :func:`analyze_with_dimensions` — the full rubric, calibrated and weighted, plus Stage4 editing.

Batches of images are driven by :mod:`services.processor.stages.stage3_batch`.
"""
from __future__ import annotations

import logging
import random
import time
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from inference.parsers import (
    _mirror_bilingual_pair,
    clean_json_response,
    default_fast_stage3_parsed,
    default_stage3_parsed,
    norm_bilingual_text,
    parse_dimensional_response,
    parse_fast_vlm_response,
    parse_note_from_parsed,
)
from services.cache.stage3_cache import CACHE_HIT_META_KEY, Stage3PHashCache, stage3_content_key
from services.processor.stages.stage3_inference import (
    Stage3InferenceClient,
    exception_retryable,
    inference_call_kwargs,
    response_degraded,
    response_ok,
    response_retryable,
    stage3_inference_request_metadata,
)
from services.processor.stages.stage3_output_validation import (
    classify_parse_failure,
    sanitize_stage3_parsed,
)
from services.processor.stages.stage3_postprocess import (
    apply_dynamic_weights,
    calibrate_dimension_scores,
    copy_dimensions_for_audit,
    weighted_ai_score,
)
from services.processor.stages.stage3_prompt_builder import (
    STAGE3_LIFESTYLE_PROMPT_VERSION,
    STAGE3_PROMPT_VERSION,
    build_stage3_fast_prompt,
    build_stage3_prompt,
    stage3_analysis_mode,
)
from services.processor.stages.stage4_editing_runner import (
    maybe_run_stage4_editing,
    stage4_editing_settings,
)
from utils.config_loader import ConfigLoader
from utils.stage3_result import (
    assert_stage3_result_consistent,
    attach_stage3_result,
    empty_dimension_slots_none,
    fast_stage3_result,
    full_stage3_result,
)

logger = logging.getLogger(__name__)

# Bump when the fast prompt shape changes (audit / A-B tests).
STAGE3_FAST_PROMPT_PROFILE = "fast-v3-semantic-gate"

_FAST_STRICT_SUFFIX = (
    '\nEmit only: {"score":<number 0-100>,"verdict":"<one line>",'
    '"tags":["t1","t2"],"mood_tags":["孤独"],'
    '"semantic_gate":{"is_present":<boolean>,"types":[],'
    '"severity":<0-3>,"confidence":<0-1>,"evidence":"<visible fact>"}}\n'
)


def blur_effective(stage1_features: Mapping[str, Any] | None) -> Optional[str]:
    """Stage1 ``blur_type``, or ``None`` when absent/blank."""
    return str((stage1_features or {}).get("blur_type") or "").strip() or None


# --- result cache -----------------------------------------------------------------


def stage3_cache_key(
    config: Dict[str, Any],
    image_path: str,
    stage1_features: Optional[Dict[str, Any]],
    *,
    mode: str,
) -> str | None:
    """Content key covering everything that can change a score.

    ``mode`` is ``"fast_first"`` or ``"full"``: the two strategies store different results.
    """
    features = stage1_features or {}
    prompt_args = {
        "blur_eff": blur_effective(features),
        "stage1_features": stage1_features,
        "analysis_mode": stage3_analysis_mode(config),
    }
    not_scoring_inputs = {"path", "phash", "width", "height", "orientation", "content_digest"}
    return stage3_content_key(
        image_path,
        {
            "scoring_version": "2026-11-scoring-v2",
            "mode": mode,
            "model": config.get("model"),
            "stage3": config.get("stage3"),
            "stage4_editing": config.get("stage4_editing"),
            "evaluation": config.get("evaluation"),
            "features": {k: v for k, v in features.items() if k not in not_scoring_inputs},
            "full_prompt": build_stage3_prompt(**prompt_args),
            "fast_prompt": build_stage3_fast_prompt(**prompt_args),
        },
        # Decoded-pixel digest from Stage2, so the key does not re-read the file.
        content_digest=features.get("content_digest"),
    )


def cached_stage3_result(
    cache: Stage3PHashCache | None,
    config: Dict[str, Any],
    image_path: str,
    stage1_features: Optional[Dict[str, Any]],
    *,
    mode: str,
) -> Dict[str, Any] | None:
    """Cached Stage3 result with its metadata marked as a cache hit, else ``None``."""
    if cache is None:
        return None
    cached = cache.get_cached_result(stage3_cache_key(config, image_path, stage1_features, mode=mode))
    if cached is None:
        return None
    hit = dict(cached.pop(CACHE_HIT_META_KEY, {}))
    logger.info(
        "Stage3 VLM cache %s hit image=%s content_key=%s",
        hit.get("kind"),
        Path(image_path).name,
        hit.get("content_key"),
    )
    meta = dict(cached.get("stage3_meta") or {})
    meta.update(
        prompt_profile=meta.get("prompt_profile") or STAGE3_PROMPT_VERSION,
        blur_effective=blur_effective(stage1_features),
        latency_ms=0.1,
        outcome="cache_hit",
        cache_hit=hit,
        latency_breakdown=_latency_breakdown({}, 0.0),
    )
    return {**cached, "stage3_meta": meta, "error": False}


# --- one image, one pass ----------------------------------------------------------


def _latency_breakdown(timing: Mapping[str, float], total_sec: float) -> Dict[str, float]:
    queue_wait = timing.get("queue_wait_sec", 0.0)
    model_infer = timing.get("model_infer_sec", 0.0)
    return {
        "queue_wait_sec": round(queue_wait, 2),
        "model_infer_sec": round(model_infer, 2),
        "postprocess_sec": round(max(0.0, total_sec - queue_wait - model_infer), 2),
    }


def _token_counts(response: Mapping[str, Any]) -> Dict[str, int]:
    """Provider token counts (Ollama / vLLM key names) for the model_runs ledger."""
    metadata = response.get("metadata") or {}
    out: Dict[str, int] = {}
    try:
        for name, keys in (
            ("prompt_tokens", ("prompt_eval_count", "prompt_tokens")),
            ("completion_tokens", ("eval_count", "completion_tokens")),
        ):
            value = metadata.get(keys[0]) or metadata.get(keys[1])
            if value is not None:
                out[name] = int(value)
    except Exception:
        logger.debug("unreadable token counts in response metadata", exc_info=True)
    return out


class _Stage3Pass:
    """Inference, retries, timing and parsing common to the fast and full passes.

    Subclasses provide the prompt, the parser and :meth:`success`.
    """

    mode: str
    log_label: str  # prefix that tells the two passes apart in the logs
    lifestyle_profile: str
    default_profile: str

    def __init__(
        self,
        client: Stage3InferenceClient,
        config: Dict[str, Any],
        image_path: str,
        *,
        stage1_features: Optional[Dict[str, Any]],
        queue_priority: int,
        log_context: dict[str, Any] | None,
        inference_extra_metadata: Dict[str, Any] | None,
        max_retries: int,
    ) -> None:
        self.client = client
        self.config = config
        self.image_path = image_path
        self.image = Path(image_path).name
        self.features = stage1_features
        self.queue_priority = queue_priority
        self.log_context = log_context
        self.metadata = stage3_inference_request_metadata(config, inference_extra_metadata, mode=self.mode)
        self.max_retries = max_retries
        self.blur_eff = blur_effective(stage1_features)
        self.prompt_args = {
            "blur_eff": self.blur_eff,
            "stage1_features": stage1_features,
            "analysis_mode": stage3_analysis_mode(config),
        }
        self.attempt = 0
        self.response: Dict[str, Any] = {}
        self.timing = {"queue_wait_sec": 0.0, "model_infer_sec": 0.0}
        self._started = time.perf_counter()

    # hooks

    def prompt(self, *, strict: bool) -> str:
        raise NotImplementedError

    def num_predict(self, *, strict: bool) -> int | None:
        raise NotImplementedError

    def parse(self, clean: str, raw: str) -> Dict[str, Any]:
        raise NotImplementedError

    def fallback_parsed(self) -> Dict[str, Any]:
        raise NotImplementedError

    def success(self, parsed: Dict[str, Any], meta: Dict[str, Any], flags: Dict[str, bool]) -> Dict[str, Any]:
        raise NotImplementedError

    def cached(self) -> Dict[str, Any] | None:
        return None

    # skeleton

    def run(self, prefetched: Dict[str, Any] | None = None) -> Dict[str, Any]:
        """Score the image; transport failures are retried with backoff, never raised.

        ``prefetched`` is the response to the first attempt when the caller already submitted it.
        """
        while True:
            self.response = {}
            try:
                if prefetched is None and self.attempt == 0:
                    hit = self.cached()
                    if hit is not None:
                        return hit
                self.response = self._first_response(prefetched)
                if response_ok(self.response):
                    return self._score()
                error = self.response.get("error")
                if not self._can_retry(response_retryable(self.response)):
                    return self._error(
                        f"API Error: {self.response.get('error', 'Unknown error')}",
                        "vlm_error",
                        error_detail=str(self.response.get("error", ""))[:300],
                    )
                logger.warning(
                    "%sVLM non-success (retryable) image=%s attempt=%s err=%s",
                    self.log_label, self.image, self.attempt, error,
                )
            except Exception as e:
                if not self._can_retry(exception_retryable(e)):
                    logger.error("%sanalysis failed after %s retries: %s", self.log_label, self.max_retries, e)
                    return self._error(
                        f"Error: {type(e).__name__}",
                        "exception",
                        error_type=type(e).__name__,
                        error_msg=str(e)[:400],
                    )
                logger.warning(
                    "%sStage3 retryable error image=%s attempt=%s: %s",
                    self.log_label, self.image, self.attempt, e,
                )
            # Exponential backoff with jitter.
            time.sleep(min(8.0, 0.4 * 2**self.attempt) * (0.85 + 0.3 * random.random()))
            self.attempt += 1
            prefetched = None

    def _can_retry(self, transient: bool) -> bool:
        return transient and self.attempt < self.max_retries

    def _first_response(self, prefetched: Dict[str, Any] | None) -> Dict[str, Any]:
        if prefetched is None:
            return self._infer(strict=False)
        self._add_timing(prefetched, 0.0)
        return prefetched

    def _infer(self, *, strict: bool) -> Dict[str, Any]:
        metadata = dict(self.metadata)
        num_predict = self.num_predict(strict=strict)
        if num_predict is not None:
            metadata["num_predict"] = num_predict
        prompt = self.prompt(strict=strict)
        started = time.perf_counter()
        response = self.client.predict(
            self.image_path,
            prompt,
            **inference_call_kwargs(self.log_context, metadata, priority=self.queue_priority),
        )
        self._add_timing(response, time.perf_counter() - started)
        return response

    def _add_timing(self, response: Dict[str, Any], wall_sec: float) -> None:
        if not response_ok(response):
            return
        metadata = response.get("metadata") or {}
        queue_wait = float(metadata.get("queue_wait_sec") or 0.0)
        provider_ms = (metadata.get("inference_ledger") or {}).get("provider_latency_ms")
        self.timing["queue_wait_sec"] += queue_wait
        self.timing["model_infer_sec"] += (
            float(provider_ms) / 1000.0 if provider_ms is not None else max(0.0, wall_sec - queue_wait)
        )

    def _parse_response(self, response: Dict[str, Any]) -> Dict[str, Any]:
        raw = (response.get("text") or "").strip()
        return self.parse(clean_json_response(raw), raw)

    def _score(self) -> Dict[str, Any]:
        """Parse the answer, asking once more with a stricter prompt before giving up."""
        note: Dict[str, Any] = {"parse_attempts": 1}
        answer = self.response
        parsed = self._parse_response(answer)
        if not parsed:
            self.on_parse_miss()
            answer = self._infer(strict=True)
            note["parse_attempts"] = 2
            if response_ok(answer):
                parsed = self._parse_response(answer)
            else:
                logger.warning(
                    "%sStage3 strict-retry inference failed image=%s err=%s",
                    self.log_label, self.image, answer.get("error"),
                )

        unparsed = not parsed
        if unparsed:
            logger.warning("%sStage3 parse exhausted — analysis unavailable image=%s", self.log_label, self.image)
            note["used_fallback_defaults"] = True
        parsed = sanitize_stage3_parsed(parsed or self.fallback_parsed())
        note.update(parse_note_from_parsed(parsed))
        if unparsed:
            note["parse_status"] = "fail"

        degraded = response_degraded(answer) and not unparsed
        outcome = "fallback_defaults" if unparsed else "degraded_inference" if degraded else "success"
        return self.success(
            parsed,
            self._meta(outcome, note),
            {"error": unparsed, "inference_degraded": degraded},
        )

    def on_parse_miss(self) -> None:
        """Called before the strict retry."""

    def elapsed_sec(self) -> float:
        return time.perf_counter() - self._started

    def _meta(self, outcome: str, extra: Dict[str, Any]) -> Dict[str, Any]:
        elapsed = self.elapsed_sec()
        lifestyle = self.prompt_args["analysis_mode"] == "lifestyle"
        return {
            "attempt": self.attempt,
            "max_retries": self.max_retries,
            "blur_effective": self.blur_eff,
            "latency_ms": round(elapsed * 1000.0, 1),
            "prompt_profile": self.lifestyle_profile if lifestyle else self.default_profile,
            "outcome": outcome,
            **extra,
            "latency_breakdown": _latency_breakdown(self.timing, elapsed),
            **_token_counts(self.response),
        }

    def _error(self, reason: str, outcome: str, **detail: str) -> Dict[str, Any]:
        return {
            "score": 0,
            "reason": reason,
            "tags": [],
            "dimensions": {},
            "dimensions_raw": {},
            "weakness": "",
            "dimension_comments": {},
            "editing_suggestions": [],
            "stage3_postprocess": None,
            "stage3_meta": self._meta(outcome, detail),
            "error": True,
        }


class _FastPass(_Stage3Pass):
    mode = "fast"
    log_label = "Fast "
    lifestyle_profile = f"{STAGE3_LIFESTYLE_PROMPT_VERSION}_fast"
    default_profile = STAGE3_FAST_PROMPT_PROFILE

    def __init__(self, *args: Any, fast_num_predict: int, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fast_num_predict = int(fast_num_predict)

    def prompt(self, *, strict: bool) -> str:
        return build_stage3_fast_prompt(**self.prompt_args) + (_FAST_STRICT_SUFFIX if strict else "")

    def num_predict(self, *, strict: bool) -> int:
        if strict:
            return max(self.fast_num_predict, 280)
        return int(self.metadata.get("num_predict") or self.fast_num_predict)

    def parse(self, clean: str, raw: str) -> Dict[str, Any]:
        return parse_fast_vlm_response(clean, raw)

    def fallback_parsed(self) -> Dict[str, Any]:
        return default_fast_stage3_parsed()

    def _error(self, reason: str, outcome: str, **detail: str) -> Dict[str, Any]:
        return {**super()._error(reason, outcome, **detail), "fast_ai_score": 0.0, "verdict": ""}

    def success(self, parsed: Dict[str, Any], meta: Dict[str, Any], flags: Dict[str, bool]) -> Dict[str, Any]:
        verdict_raw = parsed.get("verdict")
        verdict_bi = _mirror_bilingual_pair(
            verdict_raw if isinstance(verdict_raw, dict) else norm_bilingual_text(verdict_raw)
        )
        verdict = verdict_bi["zh"] or verdict_bi["en"] or ""
        score = float(parsed["score"])
        result: Dict[str, Any] = {
            "score": score,
            "fast_ai_score": score,
            "reason": verdict,
            "reason_bilingual": verdict_bi,
            "verdict": verdict,
            "verdict_bilingual": verdict_bi,
            "tags": list(parsed.get("tags") or []),
            "mood_tags": list(parsed.get("mood_tags") or []),
            "semantic_gate": parsed.get("semantic_gate"),
            "dimensions": empty_dimension_slots_none(),
            "dimensions_raw": {},
            "weakness": "",
            "dimension_comments": {},
            "editing_suggestions": [],
            "stage3_postprocess": None,
            "stage3_meta": meta,
            **flags,
        }
        attach_stage3_result(
            result,
            fast_stage3_result(score=score, verdict=verdict, inference_degraded=flags["inference_degraded"]),
        )
        if flags["error"]:
            result["stage3_result"]["confidence"] = 0.0
        assert_stage3_result_consistent(result)
        return result


class _FullPass(_Stage3Pass):
    mode = "full"
    log_label = ""
    lifestyle_profile = STAGE3_LIFESTYLE_PROMPT_VERSION
    default_profile = STAGE3_PROMPT_VERSION

    def __init__(self, *args: Any, cache: Stage3PHashCache | None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.cache = cache

    def prompt(self, *, strict: bool) -> str:
        return build_stage3_prompt(strict_retry=strict, **self.prompt_args)

    def num_predict(self, *, strict: bool) -> int | None:
        return 512 if strict else None

    def parse(self, clean: str, raw: str) -> Dict[str, Any]:
        return parse_dimensional_response(clean, raw)

    def fallback_parsed(self) -> Dict[str, Any]:
        return default_stage3_parsed()

    def on_parse_miss(self) -> None:
        raw = (self.response.get("text") or "").strip()
        clean = clean_json_response(raw)
        logger.warning(
            "Stage3 parse miss — retry prompt image=%s clean_len=%s kind=%s",
            self.image,
            len(clean),
            classify_parse_failure(clean_json=clean, raw_text=raw),
        )

    def cached(self) -> Dict[str, Any] | None:
        hit = cached_stage3_result(self.cache, self.config, self.image_path, self.features, mode="full")
        if hit is not None:
            self._add_editing(hit, from_cache=True)
        return hit

    def success(self, parsed: Dict[str, Any], meta: Dict[str, Any], flags: Dict[str, bool]) -> Dict[str, Any]:
        dimensions_raw = copy_dimensions_for_audit(parsed["dimensions"])
        dimensions, calibration = calibrate_dimension_scores(dimensions_raw, self.features, self.blur_eff)
        weights_base = ConfigLoader.get_evaluation_weights(self.config, self.blur_eff)
        weights = apply_dynamic_weights(weights_base, self.features, self.blur_eff)
        score = weighted_ai_score(dimensions, weights)
        if calibration.get("caps"):
            logger.info(
                "stage3_calibration image=%s dims=%s",
                self.image,
                [c.get("dimension") for c in calibration["caps"]],
            )

        strongest = norm_bilingual_text(parsed.get("strongest_aspect"))
        weakest = norm_bilingual_text(parsed.get("weakest_aspect"))
        verdict = strongest["zh"] or strongest["en"] or ""
        result: Dict[str, Any] = {
            "score": score,
            "reason": verdict,
            "reason_bilingual": strongest,
            "tags": parsed.get("tags", []),
            "mood_tags": list(parsed.get("mood_tags") or []),
            "semantic_gate": parsed.get("semantic_gate"),
            "dimensions": dimensions,
            "dimensions_raw": dimensions_raw,
            "weakness": weakest["zh"] or weakest["en"] or "",
            "weakness_bilingual": weakest,
            "dimension_comments": parsed.get("dimension_comments", {}),
            "editing_suggestions": [],
            "stage3_postprocess": {
                "weights_base": dict(weights_base),
                "weights_effective": weights,
                "dimensions_raw": dimensions_raw,
                "calibration": calibration,
                "blur_effective": self.blur_eff,
            },
            "stage3_meta": meta,
            **flags,
        }
        self._add_editing(result, from_cache=False)
        # Editing may have called the model again: restate the latency for the whole pass.
        elapsed = self.elapsed_sec()
        meta.update(
            latency_ms=round(elapsed * 1000.0, 1),
            latency_breakdown=_latency_breakdown(self.timing, elapsed),
        )
        attach_stage3_result(
            result,
            full_stage3_result(
                score=score,
                verdict=verdict,
                dimensions_cal=dimensions,
                inference_degraded=flags["inference_degraded"],
                used_fallback_defaults=flags["error"],
            ),
        )
        assert_stage3_result_consistent(result)
        if self.cache is not None:
            self.cache.store_result(
                stage3_cache_key(self.config, self.image_path, self.features, mode="full"), result
            )
        return result

    def _add_editing(self, result: Dict[str, Any], *, from_cache: bool) -> None:
        """Merge the optional Stage4 editing suggestions into ``result``."""
        settings = stage4_editing_settings(self.config)
        if not settings["enabled"]:
            return
        if from_cache and (settings["skip_on_cache_hit"] or result.get("editing_suggestions")):
            return
        suggestions, adjustments, editing_meta = maybe_run_stage4_editing(
            inference_client=self.client,
            config=self.config,
            image_path=self.image_path,
            stage3_success=result,
            queue_priority=self.queue_priority,
            log_context=self.log_context,
            inference_extra_metadata=self.metadata,
            infer_acc=self.timing,
            used_fallback_defaults=bool(result.get("error")),
        )
        result["editing_suggestions"] = suggestions
        if adjustments:
            result["editing_adjustments"] = adjustments
        meta = result["stage3_meta"]
        meta["stage4_editing"] = editing_meta
        meta["latency_breakdown"] = _latency_breakdown(self.timing, float(meta.get("latency_ms") or 0) / 1000.0)


def analyze_stage3_fast(
    inference_client: Stage3InferenceClient,
    config: Dict[str, Any],
    image_path: str,
    *,
    stage1_features: Optional[Dict[str, Any]] = None,
    queue_priority: int = 0,
    log_context: dict[str, Any] | None = None,
    inference_extra_metadata: Dict[str, Any] | None = None,
    prefetched_primary_response: Optional[Dict[str, Any]] = None,
    max_retries: int = 2,
    fast_num_predict: int = 220,
) -> Dict[str, Any]:
    """Fast pass: one 0–100 score, a one-line verdict and tags; rubric slots stay ``None``."""
    return _FastPass(
        inference_client,
        config,
        image_path,
        stage1_features=stage1_features,
        queue_priority=queue_priority,
        log_context=log_context,
        inference_extra_metadata=inference_extra_metadata,
        max_retries=max_retries,
        fast_num_predict=fast_num_predict,
    ).run(prefetched_primary_response)


def analyze_with_dimensions(
    inference_client: Stage3InferenceClient,
    config: Dict[str, Any],
    image_path: str,
    *,
    stage1_features: Optional[Dict[str, Any]] = None,
    queue_priority: int = 0,
    log_context: dict[str, Any] | None = None,
    inference_extra_metadata: Dict[str, Any] | None = None,
    prefetched_primary_response: Optional[Dict[str, Any]] = None,
    max_retries: int = 2,
    stage3_cache: Stage3PHashCache | None = None,
) -> Dict[str, Any]:
    """Full pass: per-dimension scores, calibrated by ``stage1_features`` and weighted."""
    return _FullPass(
        inference_client,
        config,
        image_path,
        stage1_features=stage1_features,
        queue_priority=queue_priority,
        log_context=log_context,
        inference_extra_metadata=inference_extra_metadata,
        max_retries=max_retries,
        cache=stage3_cache,
    ).run(prefetched_primary_response)
