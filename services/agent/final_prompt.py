"""Lean prompt for the final prose answer: tool results in, photo citations as ``{ref_N}`` out."""
from __future__ import annotations

from typing import Any

from services.agent.context_governance import working_memory_prompt_block
from services.agent.groundedness import (
    format_ref_index_block,
    ordered_ref_files,
    redact_filenames_to_refs,
)

# Clean, minimal context used to force a final answer. Weaker chat models (e.g. llava)
# revert to "how can I help?" when the heavy tool-protocol system prompt + role:"tool"
# messages are present, but answer correctly from a lean prompt that inlines the data.
#
# File cites must use {ref_N} placeholders (resolved in code). Models must not emit
# real filenames — that is how we structurally prevent DSC_xxxx hallucinations.
_FINAL_ANSWER_SYSTEM = (
    "You are a concise assistant. Answer the user's question using ONLY the provided tool "
    "results. Do not output JSON and do not mention tools. When metadata includes recipe / "
    "rationale / pick_reasons / why, briefly explain the selection criteria and 1–3 example "
    "photos with their why lines — do not invent scores. When SESSION CONTEXT lists user "
    "preferences or last_files, honor them in wording and framing — still never invent photo data. "
    "PHOTO CITATIONS: when a PHOTO REFS index is present, cite photos ONLY as {ref_0}, "
    "{ref_1}, … placeholders — never write real filenames (.jpg / .ARW / etc.). "
    "Example: 这几张照片里 {ref_0} 构图最好，{ref_1} 是抓拍瞬间。 "
    "For apply_film_vibe / recommend_film_for_photo: reply in 1–2 short Chinese sentences from "
    "metadata.reply_zh or output only — do NOT list filenames or ref placeholders."
)
_FINAL_ANSWER_NUDGE = (
    "Using ONLY the tool results already shown above, answer my question now in plain, "
    "natural language. Prefer citing metadata.rationale and a few pick_reasons/why lines "
    "when present. If PHOTO REFS are listed, cite photos only as {ref_0}/{ref_1}/… — "
    "never write real filenames. For film-vibe tools, copy metadata.reply_zh (or output) "
    "and stop — do not enumerate files. Do NOT output JSON and do NOT call any more tools."
)
_PREFS_SECTION_PREFIX = "LONG-TERM USER PREFERENCES"


def _prefs_block_from_system(system_prompt: str) -> str:
    """Pull the durable-prefs section out of the full (tool-protocol) system prompt."""
    if not system_prompt or _PREFS_SECTION_PREFIX not in system_prompt:
        return ""
    for chunk in system_prompt.split("\n\n"):
        if chunk.strip().startswith(_PREFS_SECTION_PREFIX):
            return chunk.strip()
    return ""


def build_final_answer_messages(
    user_text: str,
    observations: list[str],
    *,
    system_prompt: str,
    tool_calls: list[dict[str, Any]],
    working_memory: dict[str, Any],
) -> list[dict[str, str]]:
    """Tool results + prefs + working memory, without the tool-call protocol.

    Known filenames in tool results are redacted to ``{ref_N}`` and a PHOTO REFS
    index is appended so the model cannot copy real basenames into the prose.
    """
    ref_files = ordered_ref_files(tool_calls, working_memory=working_memory)
    results = "\n".join(observations) if observations else "(no tool results)"
    if ref_files:
        results = redact_filenames_to_refs(results, ref_files)

    system = _FINAL_ANSWER_SYSTEM
    context = [_prefs_block_from_system(system_prompt), working_memory_prompt_block(working_memory)]
    if any(context):
        system += (
            "\n\nSESSION CONTEXT (honor when wording; do not invent data beyond tool results):\n"
            + "\n\n".join(filter(None, context))
        )
    user = [
        f"Question: {user_text}",
        f"Tool results:\n{results}",
        format_ref_index_block(ref_files),
        _FINAL_ANSWER_NUDGE,
    ]
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": "\n\n".join(filter(None, user))},
    ]
