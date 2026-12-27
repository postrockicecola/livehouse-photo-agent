"""What the dialogue remembers between turns: last results, selection history, active task.

``state`` is the JSON snapshot persisted per conversation; every change goes through
:func:`compress_working_memory` so it stays bounded.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Optional

from services.agent.context_governance import compress_working_memory
from services.agent.skills.base import SkillResult

_TASK_CONTINUATION_RE = re.compile(
    r"(继续|接着|上次|上一轮|刚才|再|然后|改成|调整|排除|剔除|continue|resume|again)",
    re.IGNORECASE,
)
_SCALAR = (str, int, float, bool)


def _pick_scalars(source: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {key: source[key] for key in keys if isinstance(source.get(key), _SCALAR)}


class WorkingMemory:
    def __init__(self, state: Optional[dict[str, Any]] = None) -> None:
        self.state: dict[str, Any] = compress_working_memory(state or {})
        self.begin_turn("")

    def begin_turn(self, user_text: str) -> None:
        self._user_text = user_text
        self._selection_id: Optional[str] = None  # one selection record per turn

    # ------------------------------------------------------------- tool results

    def record_tool(self, name: str, args: dict[str, Any], result: SkillResult) -> None:
        state = self.state
        meta = result.metadata or {}
        state["last_tool"] = name
        if args.get("query") is not None:
            key = "last_archive_query" if name == "archive_search" else "last_query"
            state[key] = args["query"]
        # Prefer explicit result files; gallery_select exposes selected_keys instead.
        raw_files = meta.get("files") or meta.get("selected_keys") or args.get("files")
        if raw_files:
            files = [str(f) for f in raw_files if str(f or "").strip()]
            if name == "archive_search":
                state["last_archive_hits"] = files
            else:
                state["last_files"] = files
                self._record_selection(name, args, files)
        if meta.get("citations"):
            state["last_citations"] = list(meta["citations"])
        if name == "submit_curation_job" and meta.get("job_id"):
            state["pending_curation_job_id"] = str(meta["job_id"])
            state["pending_curation_status"] = str(meta.get("status") or "queued")
        if name in ("poll_curation_job", "cancel_curation_job") and meta.get("status"):
            state["pending_curation_status"] = str(meta["status"])
        self._save_task(self._advance_task(name, args, result))

    def _record_selection(self, name: str, args: dict[str, Any], files: list[str]) -> None:
        """Search then select in one turn refine the same history record."""
        if name not in ("gallery_search", "gallery_select") or not files:
            return
        history = [
            dict(row) for row in self.state.get("selection_history") or [] if isinstance(row, dict)
        ]
        record = next(
            (r for r in history if self._selection_id and r.get("selection_id") == self._selection_id),
            None,
        )
        if record is not None:
            record["files"] = list(files)
            if args.get("query") is not None:
                record["query"] = str(args["query"] or "")
        else:
            previous = [int(r["turn_id"]) for r in history if str(r.get("turn_id") or "").isdigit()]
            turn_id = max(previous, default=0) + 1
            self._selection_id = f"sel_{turn_id:03d}"
            history.append(
                {
                    "turn_id": turn_id,
                    "selection_id": self._selection_id,
                    "query": str(args.get("query") or self.state.get("last_query") or ""),
                    "files": list(files),
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }
            )
        self.state["selection_history"] = history
        self.state["active_selection_id"] = self._selection_id

    # ------------------------------------------------------------- active task

    def plan_task(self, specialist: str, plan: Optional[dict[str, Any]]) -> None:
        """Start a task from a candidate plan, or resume the current one on 「继续…」."""
        existing = self.state.get("active_task")
        if isinstance(existing, dict) and _TASK_CONTINUATION_RE.search(self._user_text):
            self._save_task(
                {
                    **existing,
                    "last_request": self._user_text,
                    "status": "in_progress",
                    "last_error": "",
                }
            )
            return
        if not plan and specialist == "general":
            return

        tools: list[str] = []
        constraints: dict[str, Any] = {}
        for call in (plan or {}).get("calls") or []:
            args = call["args"]
            tools.append(call["tool"])
            constraints |= _pick_scalars(args, ("query", "limit", "recipe"))
            goal = args.get("selection_goal")
            if isinstance(goal, dict):
                constraints |= _pick_scalars(goal, ("count", "subject", "style", "platform"))
        if plan and plan.get("select_after_search"):
            tools.append("gallery_select")
        steps = [
            {"id": f"step_{i}", "tool": tool, "status": "pending"}
            for i, tool in enumerate(tools, start=1)
        ]
        self._save_task(self._new_task("planning", steps=steps, constraints=constraints))

    def finish_task(self) -> None:
        task = self.state.get("active_task")
        if not isinstance(task, dict) or task.get("status") == "waiting":
            return
        steps = [step for step in task.get("steps") or [] if isinstance(step, dict)]
        if task.get("last_error"):
            status = "needs_attention"
        elif any(step.get("status") == "pending" for step in steps):
            status = "paused"
        else:
            status = "completed"
        self._save_task({**task, "status": status})

    def _new_task(self, status: str, **fields: Any) -> dict[str, Any]:
        return {
            "schema_version": "gallery_task.v1",
            "active_goal": self._user_text,
            "last_request": self._user_text,
            "status": status,
            "steps": [],
            "completed_steps": [],
            "constraints": {},
            "last_error": "",
            **fields,
        }

    def _advance_task(
        self, name: str, args: dict[str, Any], result: SkillResult
    ) -> dict[str, Any]:
        """Return the active task with this tool result applied to its matching step."""
        raw = self.state.get("active_task")
        task = dict(raw) if isinstance(raw, dict) and raw else self._new_task("in_progress")
        steps = [dict(step) for step in task.get("steps") or [] if isinstance(step, dict)]
        step = next(
            (
                s
                for s in steps
                if s.get("tool") == name and s.get("status") in ("pending", "in_progress")
            ),
            None,
        )
        if step is None:
            step = {"id": f"step_{len(steps) + 1}", "tool": name}
            steps.append(step)

        meta = result.metadata or {}
        found = meta.get("files") or meta.get("selected_keys")
        task["last_error"] = ""
        if not result.ok or (name in ("gallery_search", "archive_search") and not found):
            step["status"] = "failed"
            task["status"] = "needs_attention"
            task["last_error"] = str(result.error or "") or f"{name} returned no files"
        elif name == "submit_curation_job" and meta.get("status") not in ("done", "failed"):
            step["status"] = "waiting"
            task["status"] = "waiting"
        else:
            step["status"] = "completed"
            task["status"] = "in_progress"
            completed = [str(value) for value in task.get("completed_steps") or []]
            if str(step["id"]) not in completed:
                completed.append(str(step["id"]))
            task["completed_steps"] = completed

        task["constraints"] = {
            **(task.get("constraints") or {}),
            **_pick_scalars(args, ("query", "limit", "recipe", "replace")),
        }
        task["steps"] = steps
        task["last_request"] = self._user_text
        return task

    def _save_task(self, task: dict[str, Any]) -> None:
        self.state = compress_working_memory({**self.state, "active_task": task})
