"""LangGraph subgraph for one Gallery / general chat turn.

Graph shape::

    START → plan ─┬→ execute_plan → evaluate ─┬→ answer → END
                  │                           └→ decide → act ⟲
                  └→ decide → act → decide ⟲ → answer → END
                                ↘ answer (plain / forced)

This is the **production** path for :class:`ConversationalAgent`, which compiles the
graph once per instance and acts as its :class:`ChatTurnHost`. The imperative loop in
``conversation.py`` is legacy opt-in only (``LIVEHOUSE_AGENT_RUNTIME=imperative``).

``answer`` only decides *what* the reply is built from (a ready text or a prompt); the
agent runs the final completion, grounding and guardrails.
"""
from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Iterator, Literal, Optional, Protocol, TypedDict

from services.agent.intent_router import route_gallery_intent
from services.agent.skills.base import SkillResult
from services.agent.specialists import assign_specialist, specialist_tool_names
from services.agent.tool_protocol import (
    MULTI_TOOL,
    all_read_only,
    expand_tool_calls,
    looks_like_tool_intent,
)

NO_ANSWER_FALLBACK = (
    "I gathered the data with the tools above but couldn't compose a final answer this "
    "turn. Please rephrase your question or ask about a specific photo or metric."
)
_MAX_PARALLEL_TOOLS = 4


class ChatTurnState(TypedDict, total=False):
    user_text: str
    max_rounds: int
    rounds_used: int
    # plan
    planned_route: Optional[dict[str, Any]]
    specialist: str
    recovery_reason: Optional[str]
    # tool loop
    tool_calls: list[dict[str, Any]]
    observations: list[str]
    seen_keys: list[str]
    pending_call: Optional[dict[str, Any]]
    force_answer: bool
    # answer: a ready reply, or the prompt that produces it
    direct_reply: Optional[str]
    answer_messages: Optional[list[dict[str, str]]]


class ChatTurnHost(Protocol):
    """What the graph needs from the agent that owns the conversation."""

    memory: Any
    skills: Any

    def complete(self, messages: list[dict[str, Any]]) -> str: ...

    def parse_tool_decision(self, raw: str) -> Optional[dict[str, Any]]: ...

    def begin_plan(self, specialist: str, plan: Optional[dict[str, Any]]) -> None: ...

    def execute_planned_route(
        self, plan: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], list[str]]: ...

    def prepare_tool_args(self, tool: str, args: dict[str, Any]) -> dict[str, Any]: ...

    def run_skill(self, tool: str, args: dict[str, Any]) -> SkillResult: ...

    def record_tool_decision(self, tool: str, args: dict[str, Any]) -> None: ...

    def record_tool_result(self, tool: str, args: dict[str, Any], result: SkillResult) -> None: ...

    def final_answer_messages(
        self, user_text: str, observations: list[str]
    ) -> list[dict[str, str]]: ...

    def emit(self, event: dict[str, Any]) -> None: ...


# answer() branch coverage checklist — keep in sync with tests marked
# ``requires_langgraph`` in ``tests/test_agent_conversation_graph.py``.
# Each entry's ``id`` must have a dedicated TestAnswerBranch* class / test.
# When adding a branch: append here, wire ``select_answer_branch``, add a test.
ANSWER_BRANCH_CHECKLIST: tuple[dict[str, str], ...] = (
    {
        "id": "film_direct",
        "when": "this turn's tools are only apply_film_vibe / recommend_film_for_photo",
        "path": "skill reply_zh as the direct reply (no PHOTO REFS / no extra model call)",
    },
    {
        "id": "lean_refs",
        "when": (
            "tool results expose files/selected_keys (ignores decide prose), "
            "or force_answer / budget after tools"
        ),
        "path": "lean PHOTO REFS prompt → finalize ({ref_N} resolve + groundedness)",
    },
    {
        "id": "direct_no_files",
        "when": (
            "decide returned plain text and lean_refs does not apply "
            "(e.g. echo/stats with no cite files, or first-turn prose)"
        ),
        "path": "direct_reply → finalize (text scan only; no placeholder index)",
    },
    {
        "id": "plain_no_tools",
        "when": "no tool_calls and no direct_reply (skills disabled / max_rounds=0)",
        "path": "plain chat_fn(memory) → finalize",
    },
)

AnswerBranchId = Literal["film_direct", "lean_refs", "direct_no_files", "plain_no_tools"]
FILM_GRADE_TOOLS = frozenset({"apply_film_vibe", "recommend_film_for_photo"})
MIN_DIRECT_PLAN_CONFIDENCE = 0.8
MIN_RESULT_RATIO = 0.5


def evaluate_planned_execution(
    planned_route: dict[str, Any] | None,
    tool_calls: list[dict[str, Any]] | None,
) -> Optional[str]:
    """Return a recovery reason when a deterministic candidate missed its goal."""
    calls = [tc for tc in (tool_calls or []) if isinstance(tc, dict)]
    if not calls:
        return "candidate plan executed no tools"

    failed = [str(tc.get("tool") or "unknown") for tc in calls if not bool(tc.get("ok"))]
    if failed:
        return f"planned tool failed: {', '.join(failed)}"

    search = next((tc for tc in reversed(calls) if tc.get("tool") == "gallery_search"), None)
    if search is None:
        return None
    meta = search.get("metadata") if isinstance(search.get("metadata"), dict) else {}
    files = [str(x) for x in (meta.get("files") or []) if str(x or "").strip()]
    if not files:
        return "gallery search returned no files"
    normalized = [value.rsplit("/", 1)[-1].lower() for value in files]
    if len(normalized) != len(set(normalized)):
        return "gallery search returned duplicate files"

    route = planned_route if isinstance(planned_route, dict) else {}
    target = 0
    for planned_call in route.get("calls") or []:
        if not isinstance(planned_call, dict) or planned_call.get("tool") != "gallery_search":
            continue
        args = planned_call.get("args") if isinstance(planned_call.get("args"), dict) else {}
        try:
            target = max(0, int(args.get("limit") or 0))
        except (TypeError, ValueError):
            target = 0
        break
    if (
        bool(route.get("select_after_search"))
        and target > 1
        and len(files) < target
        and len(files) / target < MIN_RESULT_RATIO
    ):
        return f"gallery search returned only {len(files)} of {target} requested files"
    if bool(route.get("select_after_search")):
        selection = next(
            (tc for tc in reversed(calls) if tc.get("tool") == "gallery_select"),
            None,
        )
        if selection is None:
            return "candidate plan did not execute gallery selection"
        selected_meta = (
            selection.get("metadata")
            if isinstance(selection.get("metadata"), dict)
            else {}
        )
        selected = [
            str(x)
            for x in (selected_meta.get("selected_keys") or selected_meta.get("files") or [])
            if str(x or "").strip()
        ]
        if not selected:
            return "gallery selection returned no files"
        if target > 1 and len(selected) < target and len(selected) / target < MIN_RESULT_RATIO:
            return f"gallery selection kept only {len(selected)} of {target} requested files"
    return None


def tool_calls_have_cite_files(tool_calls: list[dict[str, Any]] | None) -> bool:
    """True when any tool result exposes files the final answer may cite."""
    for tc in tool_calls or []:
        if not isinstance(tc, dict):
            continue
        meta = tc.get("metadata") if isinstance(tc.get("metadata"), dict) else {}
        for key in ("files", "selected_keys"):
            vals = meta.get(key) or []
            if isinstance(vals, list) and any(str(x or "").strip() for x in vals):
                return True
        args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
        vals = args.get("files") or []
        if isinstance(vals, list) and any(str(x or "").strip() for x in vals):
            return True
    return False


def tool_calls_are_film_only(tool_calls: list[dict[str, Any]] | None) -> bool:
    """True when every tool in this turn is a film-grade skill."""
    names = [
        str(tc.get("tool") or "")
        for tc in (tool_calls or [])
        if isinstance(tc, dict) and str(tc.get("tool") or "").strip()
    ]
    return bool(names) and all(name in FILM_GRADE_TOOLS for name in names)


def film_tool_reply(tool_calls: list[dict[str, Any]] | None) -> Optional[str]:
    """The film skills' own Chinese reply; weak models invent styles from history."""
    if not tool_calls_are_film_only(tool_calls):
        return None
    for tc in reversed(tool_calls or []):
        meta = tc.get("metadata") or {}
        reply = meta.get("reply_zh") or meta.get("error")
        if reply:
            return str(reply)
    return None


def select_answer_branch(
    *,
    has_direct: bool,
    force: bool,
    tool_calls: list[dict[str, Any]] | None,
) -> AnswerBranchId:
    """Pure branch picker for the ``answer`` node — unit-testable without LangGraph runtime.

    Mirrors ``ANSWER_BRANCH_CHECKLIST``. Changing this without updating the
    checklist + ``requires_langgraph`` tests is a review smell.
    """
    if tool_calls_are_film_only(tool_calls):
        return "film_direct"
    prefer_lean_refs = bool(tool_calls) and tool_calls_have_cite_files(tool_calls)
    if has_direct and not force and not prefer_lean_refs:
        return "direct_no_files"
    if not tool_calls and not force:
        return "plain_no_tools"
    return "lean_refs"


def chat_runtime_preference() -> str:
    raw = (os.environ.get("LIVEHOUSE_AGENT_RUNTIME") or "langgraph").strip().lower()
    if raw in ("imperative", "loop", "legacy"):
        return "imperative"
    return "langgraph"


def langgraph_available() -> bool:
    try:
        import langgraph  # noqa: F401

        return True
    except ImportError:
        return False


def tool_call_key(tool: str, args: dict[str, Any]) -> str:
    return f"{tool}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"


class _TurnNodes:
    """Graph nodes, bound to one agent."""

    def __init__(self, host: ChatTurnHost) -> None:
        self.host = host

    def plan(self, state: ChatTurnState) -> dict[str, Any]:
        """Produce a candidate Gallery plan before any model tool decision."""
        text = state["user_text"]
        match = route_gallery_intent(text) if self.host.skills is not None else None
        planned = match.to_plan() if match else None
        specialist = assign_specialist(text, planned_route=planned)
        self.host.begin_plan(specialist, planned)
        return {"planned_route": planned, "specialist": specialist}

    def execute_plan(self, state: ChatTurnState) -> dict[str, Any]:
        """Execute a semantic plan deterministically, then skip tool-selection LLM calls."""
        tool_calls, observations = self.host.execute_planned_route(state["planned_route"] or {})
        return {
            "tool_calls": tool_calls,
            "observations": observations,
            "seen_keys": [tool_call_key(tc["tool"], tc["args"]) for tc in tool_calls],
            "rounds_used": 1 if tool_calls else 0,
        }

    def evaluate(self, state: ChatTurnState) -> dict[str, Any]:
        """Check candidate-plan outcomes and expose misses to the model for recovery."""
        plan = state["planned_route"] or {}
        reason = evaluate_planned_execution(plan, state["tool_calls"])
        event = {"type": "plan_evaluation", "ok": not reason, "rule_id": plan.get("rule_id")}
        self.host.emit({**event, "reason": reason} if reason else event)
        return {"recovery_reason": reason, "force_answer": not reason}

    def decide(self, state: ChatTurnState) -> dict[str, Any]:
        """Ask the model for the next tool call, or accept its prose as the answer."""

        def decision(
            call: Optional[dict[str, Any]] = None,
            *,
            reply: Optional[str] = None,
            force_answer: bool = False,
        ) -> dict[str, Any]:
            return {"pending_call": call, "direct_reply": reply, "force_answer": force_answer}

        has_tools = bool(state["tool_calls"])
        if state["rounds_used"] >= state["max_rounds"]:
            return decision(force_answer=has_tools)

        raw = self.host.complete([*self.host.memory.messages(), *self._decide_hints(state)])
        call = self.host.parse_tool_decision(raw)
        if call is not None:
            if tool_call_key(call["tool"], call["args"]) in state["seen_keys"]:
                return decision(force_answer=True)
            return decision(call)
        if not looks_like_tool_intent(raw):
            return decision(reply=raw)
        # Broken tool JSON should not leak to the user as prose.
        return decision(force_answer=True) if has_tools else decision(reply=NO_ANSWER_FALLBACK)

    @staticmethod
    def _decide_hints(state: ChatTurnState) -> list[dict[str, str]]:
        hints: list[str] = []
        if state["recovery_reason"]:
            hints.append(
                "The deterministic candidate plan did not satisfy the user goal: "
                f"{state['recovery_reason']}. Inspect the tool observations, then choose a "
                "different tool or meaningfully changed arguments. Do not repeat an identical call."
            )
        elif state["planned_route"]:
            hints.append(
                "A low-confidence candidate plan was proposed but not executed. Treat it as "
                "a hint, validate it against the user request, and choose the best tool call: "
                f"{json.dumps(state['planned_route'], ensure_ascii=False)}"
            )
        allowed = specialist_tool_names(state["specialist"])
        if allowed is not None:
            hints.append(
                f"This turn you may only call these tools: {', '.join(sorted(allowed))}. "
                "Do not call any other tool."
            )
        return [{"role": "system", "content": hint} for hint in hints]

    def act(self, state: ChatTurnState) -> dict[str, Any]:
        """Run the pending call; an all-read-only batch runs in parallel."""
        host = self.host
        pending = state["pending_call"] or {}
        calls = [
            (call["tool"], host.prepare_tool_args(call["tool"], call["args"]))
            for call in expand_tool_calls(pending)
        ]
        if not calls:
            return {"pending_call": None}
        if (
            len(calls) > 1
            and pending.get("tool") == MULTI_TOOL
            and all_read_only([{"tool": tool} for tool, _ in calls])
        ):
            with ThreadPoolExecutor(max_workers=min(_MAX_PARALLEL_TOOLS, len(calls))) as pool:
                results = list(pool.map(lambda call: host.run_skill(*call), calls))
        else:
            results = [host.run_skill(*call) for call in calls]

        tool_calls = list(state["tool_calls"])
        observations = list(state["observations"])
        seen = list(state["seen_keys"])
        # Memory and events stay serial and in call order.
        for (tool, args), result in zip(calls, results):
            host.record_tool_decision(tool, args)
            host.record_tool_result(tool, args, result)
            tc = {"tool": tool, "args": args, "ok": result.ok, "metadata": result.metadata or {}}
            tool_calls.append(tc)
            observations.append(
                f"{tool} -> {json.dumps(result.to_observation(), ensure_ascii=False)}"
            )
            seen.append(tool_call_key(tool, args))
            host.emit({"type": "tool_call", **tc})
        # One decide-round budget per model emission (multi batch counts as one).
        return {
            "tool_calls": tool_calls,
            "observations": observations,
            "seen_keys": seen,
            "rounds_used": state["rounds_used"] + 1,
            "pending_call": None,
        }

    def answer(self, state: ChatTurnState) -> dict[str, Any]:
        """Pick what the reply is built from. Branches: see ``ANSWER_BRANCH_CHECKLIST``."""
        tool_calls = state["tool_calls"]
        direct = state["direct_reply"]
        branch = select_answer_branch(
            has_direct=direct is not None,
            force=state["force_answer"],
            tool_calls=tool_calls,
        )
        if branch == "film_direct":
            direct = film_tool_reply(tool_calls)
        elif branch != "direct_no_files":
            direct = None
        if direct is not None:
            return {"direct_reply": direct, "answer_messages": None}
        messages = (
            self.host.memory.messages()
            if branch == "plain_no_tools"
            else self.host.final_answer_messages(state["user_text"], state["observations"])
        )
        return {"direct_reply": None, "answer_messages": messages}

    @staticmethod
    def after_plan(state: ChatTurnState) -> Literal["execute_plan", "decide"]:
        plan = state["planned_route"]
        if plan and plan["confidence"] >= MIN_DIRECT_PLAN_CONFIDENCE:
            return "execute_plan"
        return "decide"

    @staticmethod
    def after_evaluate(state: ChatTurnState) -> Literal["decide", "answer"]:
        return "decide" if state["recovery_reason"] else "answer"

    @staticmethod
    def after_decide(state: ChatTurnState) -> Literal["act", "answer"]:
        return "act" if state["pending_call"] else "answer"


def compile_chat_turn_graph(host: ChatTurnHost) -> Any:
    """Compile the plan→decide/act→answer turn graph for one agent instance."""
    from langgraph.graph import END, START, StateGraph

    nodes = _TurnNodes(host)
    g = StateGraph(ChatTurnState)
    for name in ("plan", "execute_plan", "evaluate", "decide", "act", "answer"):
        g.add_node(name, getattr(nodes, name))
    g.add_edge(START, "plan")
    g.add_conditional_edges("plan", nodes.after_plan, ["execute_plan", "decide"])
    g.add_edge("execute_plan", "evaluate")
    g.add_conditional_edges("evaluate", nodes.after_evaluate, ["decide", "answer"])
    g.add_conditional_edges("decide", nodes.after_decide, ["act", "answer"])
    g.add_edge("act", "decide")
    g.add_edge("answer", END)
    return g.compile()


def iter_chat_turn(app: Any, user_text: str, max_rounds: int) -> Iterator[tuple[str, dict[str, Any]]]:
    """Run one turn, yielding ``(node_name, partial_state)`` as each node finishes."""
    state: ChatTurnState = {
        "user_text": user_text,
        "max_rounds": max_rounds,
        "rounds_used": 0,
        "planned_route": None,
        "specialist": "general",
        "recovery_reason": None,
        "tool_calls": [],
        "observations": [],
        "seen_keys": [],
        "pending_call": None,
        "force_answer": False,
        "direct_reply": None,
        "answer_messages": None,
    }
    for update in app.stream(state, stream_mode="updates"):
        for node_name, partial in update.items():
            yield node_name, dict(partial or {})
