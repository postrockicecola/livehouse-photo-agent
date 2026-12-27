"""Prompt builder for livehouse Stage3 dimensional analysis."""
from __future__ import annotations

from typing import Any

from services.processor.stages.stage1_signal_semantics import stage1_semantic_lines
from services.processor.stages.stage3_prompt_registry import (
    LIFESTYLE_PROMPT_VERSION,
    PROMPT_VERSION,
    compose_lifestyle_stage3_fast_prompt,
    compose_lifestyle_stage3_full_prompt,
    compose_stage3_fast_prompt,
    compose_stage3_full_prompt,
)

# Re-export for benchmarks, meta, and A/B hooks.
STAGE3_PROMPT_VERSION = PROMPT_VERSION
STAGE3_LIFESTYLE_PROMPT_VERSION = LIFESTYLE_PROMPT_VERSION


def stage3_analysis_mode(config: dict[str, Any] | None) -> str:
    raw = ((config or {}).get("processing") or {}).get("analysis_mode")
    return "lifestyle" if str(raw or "").strip().lower() == "lifestyle" else "livehouse"


def build_stage3_fast_prompt(
    *,
    blur_eff: str | None,
    stage1_features: dict[str, Any] | None,
    analysis_mode: str = "livehouse",
) -> str:
    """Production fast-pass prompt: one 0–100 score + tags + semantic_gate (no 8 dims).

    Example::

        build_stage3_fast_prompt(
            blur_eff="motion_blur",
            stage1_features={"laplacian_var": 80, "edge_ratio": 0.02},
        )
        # -> long English prompt that:
        #    - asks for JSON {score, verdict, dimensions:{}, tags, mood_tags, semantic_gate}
        #    - appends "Image signals: sharpness=moderate sharpness ..."
        #    - appends "Note: possible motion blur."
    """
    compose = (
        compose_lifestyle_stage3_fast_prompt
        if analysis_mode == "lifestyle"
        else compose_stage3_fast_prompt
    )
    return compose(
        blur_eff=blur_eff,
        stage1_features=stage1_features,
        stage1_line_fn=stage1_semantic_lines,
    )


def build_stage3_prompt(
    *,
    blur_eff: str | None,
    stage1_features: dict[str, Any] | None,
    strict_retry: bool = False,
    analysis_mode: str = "livehouse",
) -> str:
    """Production full-pass prompt: 8 dimension scores + bilingual aspects + semantic_gate.

    Example::

        build_stage3_prompt(
            blur_eff="artistic_motion_blur",
            stage1_features={"laplacian_var": 180, "edge_ratio": 0.09},
            strict_retry=False,
        )
        # -> domain + JSON contract + 8-dim rubric + placeholder exemplar
        #    + "Image signals: sharpness=good sharpness ..."
        #    + "Note: artistic motion blur is acceptable when the moment reads clearly."

        build_stage3_prompt(blur_eff=None, stage1_features=None, strict_retry=True)
        # -> same contract without the filled-shape exemplar;
        #    ends with "Previous output was invalid JSON. Re-emit corrected JSON only..."
    """
    compose = (
        compose_lifestyle_stage3_full_prompt
        if analysis_mode == "lifestyle"
        else compose_stage3_full_prompt
    )
    return compose(
        blur_eff=blur_eff,
        stage1_features=stage1_features,
        stage1_line_fn=stage1_semantic_lines,
        strict_retry=strict_retry,
        include_exemplar=not strict_retry,
    )
