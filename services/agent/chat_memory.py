"""Bounded conversation history: a pinned system prompt plus a trimmed message window."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from services.agent.context_governance import (
    DEFAULT_TOOL_RESULT_CHARS,
    truncate_tool_observation,
)

logger = logging.getLogger(__name__)

# Optional summarizer for evicted turns: old messages -> a short summary string.
Summarizer = Callable[[list["Message"]], str]


def approx_tokens(text: str) -> int:
    """Cheap, dependency-free token estimate (~4 chars/token). Good enough for budgeting."""
    return max(1, len(text) // 4)


@dataclass
class Message:
    role: str  # "system" | "user" | "assistant" | "tool"
    content: str
    name: Optional[str] = None  # tool name for role == "tool"

    def as_dict(self) -> dict[str, str]:
        d = {"role": self.role, "content": self.content}
        if self.name:
            d["name"] = self.name
        return d

    def tokens(self) -> int:
        return approx_tokens(self.content) + 4  # small per-message overhead


@dataclass
class ConversationMemory:
    """Bounded conversation history: a pinned system prompt + a trimmed message window.

    When the running token estimate exceeds ``max_tokens``, the oldest non-system turns
    are evicted. If a ``summarizer`` is set, evicted turns are folded into a single
    rolling summary message kept right after the system prompt, so older context is
    compressed rather than lost outright.
    """

    system_prompt: str = ""
    max_tokens: int = 2000
    summarizer: Optional[Summarizer] = None
    _summary: Optional[str] = None
    _turns: list[Message] = field(default_factory=list)

    def add_user(self, text: str) -> None:
        self._turns.append(Message("user", text))
        self._enforce_budget()

    def add_assistant(self, text: str) -> None:
        self._turns.append(Message("assistant", text))
        self._enforce_budget()

    def add_assistant_tool_call(self, tool: str, args: dict[str, Any]) -> None:
        """Record the model's tool decision so the next decide sees a complete chain.

        Protocol order is ``assistant({"tool","args"}) → tool(result)``. Skipping the
        assistant turn leaves a bare tool observation with no causal anchor.
        """
        payload = json.dumps({"tool": tool, "args": args or {}}, ensure_ascii=False)
        self.add_assistant(payload)

    def add_tool_result(self, name: str, content: str, *, max_chars: int = DEFAULT_TOOL_RESULT_CHARS) -> None:
        self._turns.append(Message("tool", truncate_tool_observation(content, max_chars=max_chars), name=name))
        self._enforce_budget()

    def _base_messages(self) -> list[Message]:
        base: list[Message] = []
        if self.system_prompt:
            base.append(Message("system", self.system_prompt))
        if self._summary:
            base.append(Message("system", f"Summary of earlier conversation:\n{self._summary}"))
        return base

    def _current_tokens(self) -> int:
        return sum(m.tokens() for m in self._base_messages()) + sum(m.tokens() for m in self._turns)

    def _enforce_budget(self) -> None:
        evicted: list[Message] = []
        # Evict oldest turns until within budget (always keep at least the last turn).
        while self._current_tokens() > self.max_tokens and len(self._turns) > 1:
            evicted.append(self._turns.pop(0))
        if evicted and self.summarizer is not None:
            try:
                prior = [Message("system", self._summary)] if self._summary else []
                self._summary = self.summarizer(prior + evicted)
            except Exception:  # summarization is best-effort; never break the chat
                logger.exception("conversation summarizer failed")

    def messages(self) -> list[dict[str, str]]:
        return [m.as_dict() for m in (self._base_messages() + self._turns)]

    @property
    def summary(self) -> Optional[str]:
        return self._summary

    @property
    def turn_count(self) -> int:
        return len(self._turns)
