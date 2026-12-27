"""Multi-turn conversational agent with memory, context-window management, and tools.

On each user turn the agent runs the LangGraph ``plan → decide/act → answer`` subgraph
(:mod:`services.agent.conversation_graph`) so the model can call Agent Skills, then makes
the final completion itself: grounding, guardrails, trace and the ``done`` event all happen
in one place (:meth:`ConversationalAgent._finish_turn`).

Design choices that keep it testable and provider-agnostic:

- The model is an injected ``ChatFn = (messages) -> str`` so unit tests use a scripted
  fake and production wires it to any ``/v1/chat/completions`` backend.
- Tool use is a bounded, explicit protocol: the model emits a single JSON object
  ``{"tool": name, "args": {...}}`` to call a skill, or plain text to answer. At most
  ``max_tool_rounds`` tool calls run per user turn, so a turn always terminates.
- Memory is the SSOT for context; the agent never silently grows an unbounded prompt.
"""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Optional

from services.agent.chat_memory import ConversationMemory
from services.agent.context_governance import DEFAULT_TOOL_RESULT_CHARS
from services.agent.conversation_graph import (
    NO_ANSWER_FALLBACK,
    chat_runtime_preference,
    compile_chat_turn_graph,
    film_tool_reply,
    iter_chat_turn,
    langgraph_available,
    tool_call_key,
)
from services.agent.final_answer import build_final_answer
from services.agent.final_prompt import build_final_answer_messages
from services.agent.groundedness import (
    build_grounding_event,
    ground_reply,
    grounding_failure_template,
    ordered_ref_files,
    resolve_ref_placeholders,
)
from services.agent.guardrails import Guardrails
from services.agent.intent_router import route_gallery_intent
from services.agent.selection_planner import apply_selection_experiences
from services.agent.skills.base import SkillRegistry, SkillResult
from services.agent.specialists import assign_specialist, specialist_allows
from services.agent.tool_protocol import (
    looks_like_tool_intent,
    parse_tool_call,
    resolve_tool_decision,
)
from services.agent.turn_trace import build_turn_trace
from services.agent.vision_context import (
    encode_focus_thumbnail,
    multimodal_user_content,
)
from services.agent.working_memory import WorkingMemory

logger = logging.getLogger(__name__)

# A chat backend: a list of {role, content} messages -> assistant text.
ChatFn = Callable[[list[dict[str, str]]], str]
# Backend may yield completion chunks; Gallery SSE still buffers → finalize → typing chunks.
StreamChatFn = Callable[[list[dict[str, str]]], Iterator[str]]
# Optional observability hook: one structured event per tool / turn boundary.
TurnHook = Callable[[dict[str, Any]], None]
SelectionExperienceLoader = Callable[[dict[str, Any], str], list[dict[str, Any]]]

_CURATION_JOB_TOOLS = ("submit_curation_job", "poll_curation_job", "cancel_curation_job")
_TYPING_CHUNK_CHARS = 4
_LANGGRAPH_REQUIRED = (
    "LangGraph is required for the production chat runtime. "
    "Install langgraph, or set LIVEHOUSE_AGENT_RUNTIME=imperative for the legacy loop."
)


@dataclass
class TurnResult:
    reply: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    working_memory: dict[str, Any] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)
    trace: dict[str, Any] = field(default_factory=dict)
    final_answer: Optional[dict[str, Any]] = None


@dataclass
class _TurnDraft:
    """Outcome of the tool phase: a ready reply, or the prompt that produces it."""

    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    direct_reply: Optional[str] = None
    messages: list[dict[str, str]] = field(default_factory=list)
    rule_id: Optional[str] = None


class ConversationalAgent:
    """A stateful, multi-turn chat agent that can call skills mid-turn.

    Production runtime is the LangGraph subgraph; set ``LIVEHOUSE_AGENT_RUNTIME=imperative``
    only for legacy / tests — missing LangGraph is a hard error, not a silent fallback.
    """

    def __init__(
        self,
        chat_fn: ChatFn,
        *,
        memory: Optional[ConversationMemory] = None,
        skills: Optional[SkillRegistry] = None,
        guardrails: Optional[Guardrails] = None,
        max_tool_rounds: int = 3,
        wrap_tool_output: bool = True,
        max_tool_result_chars: int = DEFAULT_TOOL_RESULT_CHARS,
        turn_hook: Optional[TurnHook] = None,
        working_memory: Optional[dict[str, Any]] = None,
        turn_context: Optional[dict[str, Any]] = None,
        selection_experience_loader: Optional[SelectionExperienceLoader] = None,
    ) -> None:
        self._chat = chat_fn
        self.memory = memory or ConversationMemory()
        self.skills = skills
        self._guardrails = guardrails
        self._max_tool_rounds = max(0, max_tool_rounds) if skills is not None else 0
        # First-party tool output (e.g. our own gallery DB) should NOT be fenced as
        # external/untrusted — the fence adds noise and confuses weaker models. Set
        # False for trusted skills; injection scanning still runs for observability.
        self._wrap_tool_output = wrap_tool_output
        self._max_tool_result_chars = max(512, int(max_tool_result_chars))
        self._turn_hook = turn_hook
        self._working = WorkingMemory(working_memory)
        # Per-request UI focus (focus_file / selected_files) — not persisted.
        self._turn_context: dict[str, Any] = dict(turn_context or {})
        self._selection_experience_loader = selection_experience_loader
        self._compiled_graph: Any = None
        self.last_backend: str = "langgraph"
        self._begin_turn("")
        self._bind_focus_vision()

    @property
    def working_memory(self) -> dict[str, Any]:
        """Last tool artifacts for the current dialogue (not durable prefs)."""
        return self._working.state

    def _begin_turn(self, user_text: str) -> None:
        self._user_text = user_text
        self._run_id = uuid.uuid4().hex
        self._events: list[dict[str, Any]] = []
        self._parse_fail = False
        self._parse_repaired = False
        self._grounding_rewrite_mode = "none"
        self._specialist = "general"
        self.last_trace: dict[str, Any] = {}
        self.last_final_answer: Optional[dict[str, Any]] = None
        self._working.begin_turn(user_text)

    # ---------------------------------------------------------------- one turn

    def chat(self, user_text: str) -> TurnResult:
        """Process one user turn: optional tool calls, then a final assistant reply."""
        *_, done = self.stream_chat(user_text)
        return TurnResult(
            reply=done["reply"],
            tool_calls=done["tool_calls"],
            working_memory=dict(self.working_memory),
            events=list(self._events),
            trace=dict(self.last_trace),
            final_answer=self.last_final_answer,
        )

    def stream_chat(
        self, user_text: str, *, stream_fn: Optional[StreamChatFn] = None
    ) -> Iterator[dict[str, Any]]:
        """Process one user turn, yielding events as they happen.

        Event shapes (all dicts with a ``type`` key):

        - ``{"type": "status", "phase", "message"}`` — immediate progress feedback
        - ``{"type": "tool_call", "tool", "args", "ok"}`` — a skill just ran
        - ``{"type": "token", "text"}`` — typing-effect chunk of the *finalized* reply
          (not live model tokens; see :meth:`_finish_turn`)
        - ``{"type": "done", "reply", "tool_calls", "memory_turns"}`` — turn finished, always last
        """
        self._begin_turn("")
        refuse: Optional[str] = None
        if self._guardrails is not None:
            user_text, refuse = self._guardrails.mediate_user_input(user_text)
        self._user_text = user_text
        self._working.begin_turn(user_text)
        self.memory.add_user(user_text)
        if refuse is not None:
            yield self._done_event(self._finalize(refuse), _TurnDraft())
            return

        yield {"type": "status", "phase": "thinking", "message": "正在理解你的请求…"}
        if chat_runtime_preference() == "imperative":
            draft = yield from self._tool_phase_imperative(user_text)
        else:
            draft = yield from self._tool_phase_langgraph(user_text)
        yield from self._finish_turn(draft, stream_fn)

    def _tool_phase_langgraph(self, user_text: str) -> Iterator[dict[str, Any]]:
        """Run the graph, yielding tool events; returns the :class:`_TurnDraft`."""
        self.last_backend = "langgraph"
        if self._compiled_graph is None:
            if not langgraph_available():
                raise RuntimeError(_LANGGRAPH_REQUIRED)
            self._compiled_graph = compile_chat_turn_graph(self)

        draft = _TurnDraft()
        for node, partial in iter_chat_turn(self._compiled_graph, user_text, self._max_tool_rounds):
            if node == "plan":
                draft.rule_id = (partial["planned_route"] or {}).get("rule_id")
            elif node == "answer":
                draft.direct_reply = partial["direct_reply"]
                draft.messages = partial["answer_messages"] or []
            elif partial.get("tool_calls"):
                new_calls = partial["tool_calls"][len(draft.tool_calls) :]
                draft.tool_calls = partial["tool_calls"]
                for tc in new_calls:
                    yield {"type": "tool_call", **tc}
        return draft

    def _tool_phase_imperative(self, user_text: str) -> Iterator[dict[str, Any]]:
        """Legacy loop without LangGraph; returns the :class:`_TurnDraft`."""
        draft = _TurnDraft()
        observations: list[str] = []
        match = route_gallery_intent(user_text) if self.skills is not None else None
        if match is not None:
            draft.rule_id = match.rule_id
            self.last_backend = f"routed:{match.rule_id}"
            draft.tool_calls, observations = self.execute_planned_route(match.to_plan())
            for tc in draft.tool_calls:
                yield {"type": "tool_call", **tc}
            draft.direct_reply = film_tool_reply(draft.tool_calls)
        else:
            self.last_backend = "imperative"
            seen: set[str] = set()
            for _ in range(self._max_tool_rounds):
                raw = self._chat(self.memory.messages())
                call = self.parse_tool_decision(raw)
                if call is None:
                    draft.direct_reply = NO_ANSWER_FALLBACK if looks_like_tool_intent(raw) else raw
                    return draft
                args = self.prepare_tool_args(call["tool"], call["args"])
                key = tool_call_key(call["tool"], args)
                if key in seen:
                    break
                seen.add(key)
                tc, observation = self._call_tool(call["tool"], args)
                draft.tool_calls.append(tc)
                observations.append(observation)
                yield {"type": "tool_call", **tc}
        draft.messages = (
            self.final_answer_messages(user_text, observations)
            if draft.tool_calls
            else self.memory.messages()
        )
        return draft

    def _finish_turn(
        self, draft: _TurnDraft, stream_fn: Optional[StreamChatFn]
    ) -> Iterator[dict[str, Any]]:
        """Finalize, then chunk-emit (typing effect) — not true token streaming.

        Groundedness / ``{ref_N}`` resolve need the full model reply, so the backend
        completion is always buffered first. SSE ``token`` events therefore do **not**
        imply lower time-to-first-byte; they animate the already-safe string.
        """
        reply = draft.direct_reply
        if reply is None:
            yield {"type": "status", "phase": "answering", "message": "正在整理并校验结果…"}
            reply = self._prose_or_fallback(self._complete_final(draft.messages, stream_fn))
        reply = self._finalize(reply)
        for i in range(0, len(reply), _TYPING_CHUNK_CHARS):
            yield {"type": "token", "text": reply[i : i + _TYPING_CHUNK_CHARS]}
        yield self._done_event(reply, draft)

    def _complete_final(
        self, messages: list[dict[str, str]], stream_fn: Optional[StreamChatFn]
    ) -> str:
        if stream_fn is not None:
            try:
                return "".join(piece for piece in stream_fn(messages) if piece)
            except Exception:  # transport hiccup mid-stream → fall back to one-shot
                logger.exception("stream_fn failed; falling back to non-streaming call")
        return self.complete(messages)

    def _prose_or_fallback(self, text: str) -> str:
        """The final answer must be prose: tool JSON or silence becomes a stock reply."""
        text = text.strip()
        if parse_tool_call(text) is not None or (
            text.startswith(("{", "```")) and looks_like_tool_intent(text)
        ):
            self._parse_fail = True
            return NO_ANSWER_FALLBACK
        return text or NO_ANSWER_FALLBACK

    # ---------------------------------------------- model + tools (ChatTurnHost)

    def _bind_focus_vision(self) -> None:
        """Encode focus_file thumbnail once per agent instance when base_dir is known."""
        focus = str(self._turn_context.get("focus_file") or "").strip()
        base = str(self._turn_context.get("base_dir") or "").strip()
        if not focus or not base or self._turn_context.get("_focus_image"):
            return
        img = encode_focus_thumbnail(base, focus)
        if img:
            self._turn_context["_focus_image"] = img

    def complete(self, messages: list[dict[str, Any]]) -> str:
        """Call the model, attaching the focus thumbnail to the latest user turn when present."""
        img = self._turn_context.get("_focus_image")
        if not img or not messages:
            return self._chat(messages)
        out: list[dict[str, Any]] = []
        last_user = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1)
        for i, m in enumerate(messages):
            if i == last_user:
                text = str(m.get("content") or "")
                if isinstance(m.get("content"), list):
                    out.append(m)
                else:
                    out.append({**m, "content": multimodal_user_content(text, image=img)})
            else:
                out.append(m)
        return self._chat(out)

    def parse_tool_decision(self, raw: str) -> Optional[dict[str, Any]]:
        """Parse tool JSON; one repair completion when output looks tool-ish but invalid."""
        decision = resolve_tool_decision(self.complete, self.memory.messages(), raw)
        if decision.repaired:
            self._parse_repaired = True
            self.emit(
                {
                    "type": "parse_repair",
                    "ok": decision.call is not None,
                    "tool": (decision.call or {}).get("tool"),
                }
            )
            if decision.call is None:
                self._parse_fail = True
        return decision.call

    def begin_plan(self, specialist: str, plan: Optional[dict[str, Any]]) -> None:
        self._specialist = specialist
        self._working.plan_task(specialist, plan)

    def prepare_tool_args(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """Inject Gallery focus into per-photo skills when the model/router omitted them."""
        out = dict(args or {})
        if tool in _CURATION_JOB_TOOLS:
            out.setdefault("owner", str(self._turn_context.get("owner") or "anon:default"))
            out.setdefault("session_id", str(self._turn_context.get("session_id") or "default"))
            if tool == "submit_curation_job" and not str(out.get("user_text") or "").strip():
                out["user_text"] = self._user_text
            if tool != "submit_curation_job" and not str(out.get("job_id") or "").strip():
                pending = str(self.working_memory.get("pending_curation_job_id") or "").strip()
                if pending:
                    out["job_id"] = pending
            return out
        focus = str(self._turn_context.get("focus_file") or "").strip()
        if tool == "explain_photo" and focus and not str(out.get("file") or "").strip():
            out["file"] = focus
            return out
        if tool not in ("recommend_film_for_photo", "apply_film_vibe"):
            return out
        if focus and not str(out.get("file") or "").strip() and not str(out.get("focus_file") or "").strip():
            out["focus_file"] = focus
        selected = self._turn_context.get("selected_files")
        if isinstance(selected, list) and selected and not out.get("selected_files"):
            out["selected_files"] = [str(x) for x in selected if str(x or "").strip()]
        # Recent search/select shortlist — recommend_film_for_photo can pick the top file.
        if tool == "recommend_film_for_photo" and not out.get("last_files"):
            last = self.working_memory.get("last_files")
            if isinstance(last, list) and last:
                out["last_files"] = [str(x) for x in last if str(x or "").strip()]
        return out

    def run_skill(self, tool: str, args: dict[str, Any]) -> SkillResult:
        """Dispatch one skill, rejecting tools outside this turn's specialist allowlist."""
        assert self.skills is not None
        if not specialist_allows(self._specialist, tool):
            err = f"{tool} is not available to the {self._specialist} specialist"
            return SkillResult(ok=False, error=err, metadata={"error": err})
        return self.skills.dispatch(tool, args)

    def record_tool_decision(self, tool: str, args: dict[str, Any]) -> None:
        """Persist the tool call as an assistant turn, so a result never lacks its cause."""
        self.memory.add_assistant_tool_call(tool, args)

    def record_tool_result(self, tool: str, args: dict[str, Any], result: SkillResult) -> None:
        """Update working memory and persist the observation. Pair with the decision above."""
        self._working.record_tool(tool, args, result)
        obs = json.dumps(result.to_observation(), ensure_ascii=False)
        if self._guardrails is not None:
            if self._wrap_tool_output:
                obs = self._guardrails.guard_untrusted(obs, source=f"tool:{tool}")
            else:
                # Still scan for injection (observability) without the heavy fence.
                self._guardrails.scan_input(obs, source=f"tool:{tool}")
        self.memory.add_tool_result(tool, obs, max_chars=self._max_tool_result_chars)

    def final_answer_messages(self, user_text: str, observations: list[str]) -> list[dict[str, str]]:
        return build_final_answer_messages(
            user_text,
            observations,
            system_prompt=self.memory.system_prompt or "",
            tool_calls=self._turn_tool_calls(),
            working_memory=self.working_memory,
        )

    def emit(self, event: dict[str, Any]) -> None:
        self._events.append(event)
        if self._turn_hook is None:
            return
        try:
            self._turn_hook(event)
        except Exception:
            logger.exception("conversation turn_hook failed")

    # ---------------------------------------------------------- planned routes

    def execute_planned_route(
        self, plan: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Run a deterministic plan's tool calls (no LLM tool-selection round)."""
        self._specialist = assign_specialist(self._user_text, planned_route=plan)
        rule_id = str(plan.get("rule_id") or "planned")
        tool_calls: list[dict[str, Any]] = []
        observations: list[str] = []

        def run(tool: str, args: dict[str, Any]) -> dict[str, Any]:
            tc, observation = self._call_tool(
                tool, self.prepare_tool_args(tool, args), routed=rule_id
            )
            tool_calls.append(tc)
            observations.append(observation)
            return tc

        found: list[str] = []
        for call in plan.get("calls") or []:
            tool, args = call["tool"], dict(call["args"])
            if tool == "gallery_search":
                tc = run(tool, self._with_selection_experience(plan, args))
                if tc["ok"]:
                    found = list(tc["metadata"].get("files") or [])
            else:
                run(tool, args)
        if plan.get("select_after_search") and found:
            run("gallery_select", {"files": found})
        return tool_calls, observations

    def _with_selection_experience(
        self, plan: dict[str, Any], args: dict[str, Any]
    ) -> dict[str, Any]:
        """Let past accept / reject feedback adjust a shortlist search."""
        goal = args.get("selection_goal")
        is_shortlist = (
            isinstance(goal, dict)
            or plan.get("select_after_search")
            or str(plan.get("rule_id") or "").startswith("shortlist_")
        )
        if self._selection_experience_loader is None or not is_shortlist:
            return args
        lookup = goal if isinstance(goal, dict) else {}
        cues = " ".join(str(lookup.get(key) or "") for key in ("subject", "style", "platform"))
        lookup_text = cues.strip() or str(args.get("query") or "") or self._user_text
        try:
            experiences = self._selection_experience_loader(lookup, lookup_text)
        except Exception:
            logger.exception("selection experience lookup failed")
            experiences = []
        return apply_selection_experiences(args, experiences)

    def _call_tool(
        self, tool: str, args: dict[str, Any], *, routed: Optional[str] = None
    ) -> tuple[dict[str, Any], str]:
        """Run one skill, record it, emit ``tool_call``; returns the call and its observation."""
        # The decision lands before dispatch so a crash mid-tool still leaves an anchor.
        self.record_tool_decision(tool, args)
        result = self.run_skill(tool, args)
        self.record_tool_result(tool, args, result)
        meta = dict(result.metadata or {})
        if routed:
            meta["routed"] = routed
        if not result.ok and result.error:
            meta.setdefault("error", result.error)
            meta.setdefault("reply_zh", result.error)
        elif result.ok and result.output:
            meta.setdefault("reply_zh", result.output)
        tc = {"tool": tool, "args": args, "ok": result.ok, "metadata": meta}
        self.emit({"type": "tool_call", **tc})
        observation = json.dumps({"ok": result.ok, "metadata": meta}, ensure_ascii=False)
        return tc, f"{tool} -> {observation}"

    # ---------------------------------------------------------------- wrap-up

    def _turn_tool_calls(self) -> list[dict[str, Any]]:
        return [e for e in self._events if e.get("type") == "tool_call"]

    def _finalize(self, reply: str) -> str:
        """Resolve ``{ref_N}``, dual-insurance groundedness, guardrails, commit memory.

        Order: placeholder resolve → invented-file gate → output guardrails.
        Mixed invented cites strip the unknown names; all-unknown falls back to
        :func:`grounding_failure_template`.
        """
        tool_calls = self._turn_tool_calls()
        reply = self._ground(reply, tool_calls)
        if self._guardrails is not None:
            reply = self._guardrails.mediate_output(reply)
        self._working.finish_task()
        self.last_final_answer = build_final_answer(
            reply, tool_calls=tool_calls, working_memory=self.working_memory
        ).to_dict()
        self.memory.add_assistant(reply)
        return reply

    def _ground(self, raw_model: str, tool_calls: list[dict[str, Any]]) -> str:
        ref_files = ordered_ref_files(tool_calls, working_memory=self.working_memory)
        resolved, refs = resolve_ref_placeholders(raw_model, ref_files)
        if refs.triggered:
            reply = grounding_failure_template(ref_files)
            self._grounding_rewrite_mode = "template"
            details: dict[str, Any] = {
                "reason": "oob_ref",
                "unresolved_refs": list(refs.unresolved),
            }
        else:
            reply, verdict = ground_reply(
                resolved, tool_calls=tool_calls, working_memory=self.working_memory
            )
            self._grounding_rewrite_mode = verdict.rewrite_mode or (
                "template" if verdict.triggered else "none"
            )
            if not verdict.triggered:
                return reply
            details = {"reason": verdict.reason or "invented_file", "verdict": verdict}
        self.emit(
            build_grounding_event(
                user_text=self._user_text,
                raw_model_output=raw_model,
                final_reply=reply,
                **details,
            )
        )
        return reply

    def _done_event(self, reply: str, draft: _TurnDraft) -> dict[str, Any]:
        self.last_trace = build_turn_trace(
            run_id=self._run_id,
            backend=self.last_backend,
            rule_id=draft.rule_id,
            reply=reply,
            tool_calls=draft.tool_calls,
            events=self._events,
            rewrite_mode=self._grounding_rewrite_mode,
            parse_fail=self._parse_fail,
            parse_repaired=self._parse_repaired,
        )
        event = {
            "type": "done",
            "reply": reply,
            "tool_calls": draft.tool_calls,
            "memory_turns": self.memory.turn_count,
            "working_memory": dict(self.working_memory),
            "final_answer": self.last_final_answer,
            "routed": draft.rule_id,
            "trace": self.last_trace,
            **self.last_trace,
        }
        self.emit(event)
        return event
