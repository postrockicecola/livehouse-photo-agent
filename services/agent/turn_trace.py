"""Observability summary of one chat turn (``agent_turn_trace.v1``)."""
from __future__ import annotations

from typing import Any, Optional

from services.agent.tool_protocol import parse_tool_call

_MAX_SPAN_FILES = 20


def build_turn_trace(
    *,
    run_id: str,
    backend: str,
    rule_id: Optional[str],
    reply: str,
    tool_calls: list[dict[str, Any]],
    events: list[dict[str, Any]],
    rewrite_mode: str,
    parse_fail: bool,
    parse_repaired: bool,
) -> dict[str, Any]:
    spans = []
    for call in tool_calls:
        meta = call.get("metadata") or {}
        files = meta.get("files") or meta.get("selected_keys") or []
        spans.append(
            {
                "tool": call.get("tool"),
                "ok": bool(call.get("ok")),
                "files": list(files)[:_MAX_SPAN_FILES],
            }
        )
    return {
        "schema_version": "agent_turn_trace.v1",
        "run_id": run_id or None,
        "backend": backend,
        "rule_id": rule_id,
        "rounds_used": len(tool_calls),
        "grounding_ok": all(e.get("type") != "grounding_violation" for e in events),
        "rewrite_mode": rewrite_mode,
        "parse_fail": parse_fail,
        "parse_repaired": parse_repaired,
        "guardrail_matches": [
            str(match)
            for e in events
            if e.get("type") == "guardrail" and e.get("triggered")
            for match in e.get("matches") or []
        ],
        "json_leak": parse_tool_call(reply) is not None,
        "tool_spans": spans,
    }
