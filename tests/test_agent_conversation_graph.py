"""Gallery chat LangGraph subgraph — production-path tests.

Branch coverage
---------------
Must stay in sync with ``ANSWER_BRANCH_CHECKLIST`` in
``services/agent/conversation_graph.py``. Each checklist ``id`` has a
``TestAnswerBranch<Id>`` class below, marked ``requires_langgraph``.

If langgraph is missing, those classes **fail** (see ``tests/conftest.py``),
they do not skip and they do not silently run on ``imperative``.
"""
from __future__ import annotations

import json

import pytest

from services.agent.conversation import ConversationalAgent, ConversationMemory
from services.agent.conversation_graph import (
    ANSWER_BRANCH_CHECKLIST,
    evaluate_planned_execution,
    select_answer_branch,
    tool_calls_have_cite_files,
)
from services.agent.skills.base import SkillRegistry, SkillResult
from tests.conftest import LANGGRAPH_REQUIRED_FAIL_MSG, enforce_langgraph_available

# Checklist id → owning test class name (review: counts must match).
_BRANCH_TEST_CLASSES = {
    "film_direct": "TestAnswerBranchFilmDirect",
    "lean_refs": "TestAnswerBranchLeanRefs",
    "direct_no_files": "TestAnswerBranchDirectNoFiles",
    "plain_no_tools": "TestAnswerBranchPlainNoTools",
}


def _echo_skill():
    class _Echo:
        name = "echo"
        description = "echo"
        parameters = {"type": "object", "properties": {"v": {"type": "string"}}}

        def run(self, args):
            return SkillResult(ok=True, output=str(args.get("v", "")))

    return _Echo()


def _search_skill(files: list[str]):
    class _Search:
        name = "gallery_search"
        description = "search"
        parameters = {"type": "object", "properties": {"query": {"type": "string"}}}

        def run(self, args):
            return SkillResult(
                ok=True,
                output=f"{len(files)} hits",
                metadata={"files": list(files), "count": len(files)},
            )

    return _Search()


def _recovering_search_skill(files: list[str]):
    class _Search:
        name = "gallery_search"
        description = "search with optional relaxed constraints"
        parameters = {
            "type": "object",
            "properties": {"relaxed": {"type": "boolean"}},
        }

        def run(self, args):
            hits = list(files) if args.get("relaxed") else []
            return SkillResult(
                ok=True,
                output=f"{len(hits)} hits",
                metadata={"files": hits, "count": len(hits)},
            )

    return _Search()


def _film_skill():
    class _Film:
        name = "apply_film_vibe"
        description = "film"
        parameters = {"type": "object", "properties": {}}

        def run(self, args):
            return SkillResult(
                ok=True,
                output="已套复古胶片",
                metadata={"reply_zh": "已套复古胶片风格。", "files": ["x.jpg"]},
            )

    return _Film()


def _export_skill():
    class _Export:
        name = "export_selected"
        description = "export"
        parameters = {"type": "object", "properties": {}}

        def run(self, args):
            return SkillResult(ok=True, output="exported", metadata={"files": ["x.jpg"]})

    return _Export()


def _select_skill():
    class _Select:
        name = "gallery_select"
        description = "select"
        parameters = {
            "type": "object",
            "properties": {"files": {"type": "array", "items": {"type": "string"}}},
        }

        def run(self, args):
            files = list(args.get("files") or [])
            return SkillResult(
                ok=True,
                output=f"{len(files)} selected",
                metadata={"selected_keys": files, "files": files},
            )

    return _Select()


def _scripted_chat(responses: list[str]):
    """Pop scripted model outputs; last response repeats (avoids StopIteration flakes)."""
    queue = list(responses)

    def _fn(_msgs):
        if not queue:
            return responses[-1] if responses else "ok"
        if len(queue) == 1:
            return queue[0]
        return queue.pop(0)

    return _fn


# ---------------------------------------------------------------------------
# Meta / pure helpers (no LangGraph runtime required)
# ---------------------------------------------------------------------------


def test_tool_calls_have_cite_files():
    assert tool_calls_have_cite_files([{"metadata": {"files": ["a.jpg"]}}])
    assert tool_calls_have_cite_files([{"metadata": {"selected_keys": ["b.jpg"]}}])
    assert not tool_calls_have_cite_files([{"metadata": {"files": []}}])
    assert not tool_calls_have_cite_files([{"tool": "echo", "metadata": {}}])


@pytest.mark.parametrize(
    "tool_calls,reason",
    [
        (
            [{"tool": "gallery_search", "ok": False, "metadata": {"error": "boom"}}],
            "planned tool failed",
        ),
        (
            [{"tool": "gallery_search", "ok": True, "metadata": {"count": 0, "files": []}}],
            "returned no files",
        ),
        (
            [{"tool": "gallery_search", "ok": True, "metadata": {"count": 2, "files": ["a", "b"]}}],
            "only 2 of 10",
        ),
    ],
    ids=["tool_failure", "empty_search", "insufficient_results"],
)
def test_evaluate_planned_execution_requests_recovery(tool_calls, reason):
    route = {
        "calls": [{"tool": "gallery_search", "args": {"limit": 10}}],
        "select_after_search": True,
    }
    assert reason in str(evaluate_planned_execution(route, tool_calls))


def test_evaluate_planned_execution_accepts_sufficient_results():
    route = {
        "calls": [{"tool": "gallery_search", "args": {"limit": 10}}],
        "select_after_search": True,
    }
    tool_calls = [
        {
            "tool": "gallery_search",
            "ok": True,
            "metadata": {"count": 6, "files": [f"{i}.jpg" for i in range(6)]},
        },
        {
            "tool": "gallery_select",
            "ok": True,
            "metadata": {"selected_keys": [f"{i}.jpg" for i in range(6)]},
        },
    ]
    assert evaluate_planned_execution(route, tool_calls) is None


def test_evaluate_planned_execution_rejects_duplicates_and_selection_shortfall():
    search_route = {
        "calls": [{"tool": "gallery_search", "args": {"limit": 4}}],
        "select_after_search": False,
    }
    duplicate_search = [
        {
            "tool": "gallery_search",
            "ok": True,
            "metadata": {"files": ["a.jpg", "A.JPG"]},
        }
    ]
    assert "duplicate" in str(evaluate_planned_execution(search_route, duplicate_search))

    selection_route = {
        "calls": [{"tool": "gallery_search", "args": {"limit": 10}}],
        "select_after_search": True,
    }
    selection_shortfall = [
        {
            "tool": "gallery_search",
            "ok": True,
            "metadata": {"files": [f"{i}.jpg" for i in range(10)]},
        },
        {
            "tool": "gallery_select",
            "ok": True,
            "metadata": {"selected_keys": ["0.jpg", "1.jpg"]},
        },
    ]
    assert "selection kept only 2 of 10" in str(
        evaluate_planned_execution(selection_route, selection_shortfall)
    )


def test_answer_branch_checklist_matches_test_classes():
    """Fail the suite if a checklist branch has no owning TestAnswerBranch* class."""
    ids = [b["id"] for b in ANSWER_BRANCH_CHECKLIST]
    assert len(ids) == len(set(ids)), "duplicate ANSWER_BRANCH_CHECKLIST id"
    assert set(ids) == set(_BRANCH_TEST_CLASSES), (
        f"ANSWER_BRANCH_CHECKLIST ids {sorted(ids)} must match "
        f"_BRANCH_TEST_CLASSES keys {sorted(_BRANCH_TEST_CLASSES)}"
    )
    for bid, cls_name in _BRANCH_TEST_CLASSES.items():
        assert cls_name in globals(), f"missing test class {cls_name} for branch {bid}"
        cls = globals()[cls_name]
        assert getattr(cls, "checklist_id", None) == bid
        marks = getattr(cls, "pytestmark", [])
        if not isinstance(marks, list):
            marks = [marks]
        assert any(getattr(m, "name", None) == "requires_langgraph" for m in marks), (
            f"{cls_name} must be marked requires_langgraph"
        )


def test_select_answer_branch_covers_checklist_ids():
    """Pure picker — commenting out a branch in select_answer_branch fails here."""
    cases = {
        "film_direct": select_answer_branch(
            has_direct=False,
            force=True,
            tool_calls=[{"tool": "apply_film_vibe", "metadata": {"files": ["a.jpg"]}}],
        ),
        "lean_refs": select_answer_branch(
            has_direct=True,
            force=False,
            tool_calls=[{"metadata": {"files": ["a.jpg"]}}],
        ),
        "direct_no_files": select_answer_branch(
            has_direct=True,
            force=False,
            tool_calls=[{"metadata": {}}],
        ),
        "plain_no_tools": select_answer_branch(
            has_direct=False,
            force=False,
            tool_calls=[],
        ),
    }
    assert set(cases) == {b["id"] for b in ANSWER_BRANCH_CHECKLIST}
    for bid, got in cases.items():
        assert got == bid, f"select_answer_branch for {bid} returned {got}"


def test_requires_langgraph_fail_message_is_explicit():
    assert "production" in LANGGRAPH_REQUIRED_FAIL_MSG.lower()
    assert "langgraph" in LANGGRAPH_REQUIRED_FAIL_MSG.lower()
    assert "imperative" in LANGGRAPH_REQUIRED_FAIL_MSG.lower()


def test_enforce_langgraph_available_fails_when_missing(monkeypatch):
    """Missing langgraph → fail (not skip). Proves the guard is not a no-op."""
    monkeypatch.setattr(
        "services.agent.conversation_graph.langgraph_available",
        lambda: False,
    )
    with pytest.raises(pytest.fail.Exception, match="requires_langgraph"):
        enforce_langgraph_available()


# ---------------------------------------------------------------------------
# ANSWER_BRANCH_CHECKLIST integration (production LangGraph only)
# ---------------------------------------------------------------------------


@pytest.mark.requires_langgraph
class TestSemanticPlanNode:
    def test_structured_selection_runs_plan_execute_plan_answer(self):
        reg = SkillRegistry()
        reg.register(
            _search_skill(
                ["guitar_01.jpg", "guitar_02.jpg", *[f"guitar_{i:02}.jpg" for i in range(3, 11)]]
            )
        )
        reg.register(_select_skill())
        model_calls: list[list[dict[str, str]]] = []

        def _final_only(msgs):
            model_calls.append(list(msgs))
            return "推荐 {ref_0} 和 {ref_1}。"

        agent = ConversationalAgent(
            _final_only,
            memory=ConversationMemory(system_prompt="test"),
            skills=reg,
            wrap_tool_output=False,
        )
        res = agent.chat("帮我选10张最有张力的吉他手照片发小红书")

        assert agent.last_backend == "langgraph"
        assert [tc["tool"] for tc in res.tool_calls] == [
            "gallery_search",
            "gallery_select",
        ]
        goal = res.tool_calls[0]["args"]["selection_goal"]
        assert goal["subject"] == "吉他手"
        assert goal["style"] == "tension"
        assert goal["platform"] == "xiaohongshu"
        assert len(model_calls) == 1, "plan path must skip the decide-model round"
        assert res.trace["rule_id"] == "shortlist_semantic_goal"
        assert "guitar_01.jpg" in res.reply
        task = res.working_memory["active_task"]
        assert task["status"] == "completed"
        assert [step["status"] for step in task["steps"]] == ["completed", "completed"]
        assert task["constraints"]["subject"] == "吉他手"

    def test_empty_planned_search_replans_with_changed_arguments(self):
        reg = SkillRegistry()
        reg.register(_recovering_search_skill(["wide_01.jpg", "wide_02.jpg"]))
        reg.register(_select_skill())
        agent = ConversationalAgent(
            _scripted_chat(
                [
                    json.dumps({"tool": "gallery_search", "args": {"relaxed": True}}),
                    json.dumps(
                        {
                            "tool": "gallery_select",
                            "args": {"files": ["wide_01.jpg", "wide_02.jpg"]},
                        }
                    ),
                    "放宽条件后保留 {ref_0} 和 {ref_1}。",
                ]
            ),
            memory=ConversationMemory(system_prompt="test"),
            skills=reg,
            wrap_tool_output=False,
        )

        res = agent.chat("帮我选10张最有张力的吉他手照片发小红书")

        assert [tc["tool"] for tc in res.tool_calls] == [
            "gallery_search",
            "gallery_search",
            "gallery_select",
        ]
        assert res.tool_calls[0]["metadata"]["files"] == []
        assert res.tool_calls[1]["args"]["relaxed"] is True
        assert "wide_01.jpg" in res.reply
        task = res.working_memory["active_task"]
        assert task["status"] == "completed"
        assert task["last_error"] == ""
        assert any(step["status"] == "failed" for step in task["steps"])
        assert any(
            event.get("type") == "plan_evaluation"
            and event.get("ok") is False
            and "no files" in str(event.get("reason") or "")
            for event in res.events
        )

    def test_stream_plan_emits_search_and_select_events(self):
        reg = SkillRegistry()
        reg.register(_search_skill(["guitar_01.jpg"]))
        reg.register(_select_skill())
        agent = ConversationalAgent(
            lambda _msgs: "推荐 {ref_0}。",
            memory=ConversationMemory(system_prompt="test"),
            skills=reg,
            wrap_tool_output=False,
        )

        events = list(
            agent.stream_chat("帮我选10张最有张力的吉他手照片发小红书")
        )

        assert [e["tool"] for e in events if e.get("type") == "tool_call"] == [
            "gallery_search",
            "gallery_select",
        ]
        done = [e for e in events if e.get("type") == "done"][-1]
        assert done["trace"]["rule_id"] == "shortlist_semantic_goal"


@pytest.mark.requires_langgraph
class TestAnswerBranchFilmDirect:
    """Checklist id: film_direct — film tools → skill Chinese text, no PHOTO REFS."""

    checklist_id = "film_direct"

    def test_film_route_uses_skill_text_without_model(self):
        reg = SkillRegistry()
        reg.register(_film_skill())
        model_calls: list[list[dict[str, str]]] = []

        def _should_not_run(msgs):
            model_calls.append(list(msgs))
            return "模型不该发明风格"

        agent = ConversationalAgent(
            _should_not_run,
            memory=ConversationMemory(system_prompt="test"),
            skills=reg,
            wrap_tool_output=False,
        )
        res = agent.chat("修成复古胶片风格看看")
        assert agent.last_backend == "langgraph"
        assert res.trace.get("rule_id") == "apply_film_vibe"
        assert [tc["tool"] for tc in res.tool_calls] == ["apply_film_vibe"]
        assert res.reply == "已套复古胶片风格。"
        assert model_calls == []


    def test_film_tool_without_reply_streams_lean_answer(self):
        """No skill text to reuse → same lean prompt as the non-streaming path."""
        prompts: list[str] = []

        class _SilentFilm:
            name = "recommend_film_for_photo"
            description = "film"
            parameters = {"type": "object", "properties": {}}

            def run(self, args):
                return SkillResult(ok=True, output="HP5")

        def _model(msgs):
            prompts.append("\n".join(str(m["content"]) for m in msgs))
            if len(prompts) == 1:
                return json.dumps({"tool": "recommend_film_for_photo", "args": {}})
            return "推荐 HP5。"

        reg = SkillRegistry()
        reg.register(_SilentFilm())
        agent = ConversationalAgent(_model, skills=reg)
        events = list(agent.stream_chat("你好"))
        assert events[-1]["reply"] == "推荐 HP5。"
        assert "Tool results:" in prompts[-1]


@pytest.mark.requires_langgraph
class TestAnswerBranchLeanRefs:
    """Checklist id: lean_refs — file-bearing tools → lean PHOTO REFS → finalize."""

    checklist_id = "lean_refs"

    def test_file_search_uses_lean_refs_not_decide_prose(self):
        reg = SkillRegistry()
        reg.register(_search_skill(["drum_01.jpg", "guitar_02.jpg"]))
        lean_prompts: list[str] = []
        scripted = iter(
            [
                json.dumps({"tool": "gallery_search", "args": {"query": "吉他手"}}),
                "推荐 fake_hallucinated_99.jpg 和 drum_01.jpg。",
                "构图最好的是 {ref_0}，抓拍是 {ref_1}。",
            ]
        )

        def _scripted(msgs):
            blob = "\n".join(str(m.get("content") or "") for m in msgs)
            if "PHOTO REFS —" in blob:
                lean_prompts.append(blob)
            return next(scripted)

        agent = ConversationalAgent(
            _scripted,
            memory=ConversationMemory(system_prompt="test"),
            skills=reg,
            wrap_tool_output=False,
        )
        res = agent.chat("找吉他手")
        assert agent.last_backend == "langgraph"
        assert lean_prompts, "expected lean PHOTO REFS final-answer prompt"
        assert "fake_hallucinated_99.jpg" not in res.reply
        assert "drum_01.jpg" in res.reply
        assert "guitar_02.jpg" in res.reply
        assert "{ref_" not in res.reply

    def test_invented_file_in_lean_strips_unknown(self):
        reg = SkillRegistry()
        reg.register(_search_skill(["drum_01.jpg"]))
        scripted = iter(
            [
                json.dumps({"tool": "gallery_search", "args": {"query": "鼓手"}}),
                "ignored decide prose",
                "推荐 fake_hallucinated_99.jpg 以及 drum_01.jpg，节奏不错。",
            ]
        )
        agent = ConversationalAgent(
            lambda _m: next(scripted),
            memory=ConversationMemory(system_prompt="test"),
            skills=reg,
            wrap_tool_output=False,
        )
        res = agent.chat("找鼓手")
        assert agent.last_backend == "langgraph"
        assert "fake_hallucinated_99.jpg" not in res.reply
        assert "drum_01.jpg" in res.reply
        assert "节奏不错" in res.reply
        assert any(
            e.get("type") == "grounding_violation" and e.get("triggered")
            for e in res.events
        )

    def test_stream_file_search_uses_lean_messages(self):
        reg = SkillRegistry()
        reg.register(_search_skill(["drum_01.jpg"]))
        scripted = iter(
            [
                json.dumps({"tool": "gallery_search", "args": {"query": "鼓手"}}),
                "ignored decide prose with ghost.jpg",
                "值得保留的是 {ref_0}。",
            ]
        )
        agent = ConversationalAgent(
            lambda _m: next(scripted),
            memory=ConversationMemory(system_prompt="test"),
            skills=reg,
            wrap_tool_output=False,
        )
        events = list(agent.stream_chat("找鼓手"))
        assert agent.last_backend == "langgraph"
        done = [e for e in events if e.get("type") == "done"][-1]
        assert "drum_01.jpg" in done["reply"]
        assert "ghost.jpg" not in done["reply"]
        tokens = "".join(e.get("text") or "" for e in events if e.get("type") == "token")
        assert tokens == done["reply"]


@pytest.mark.requires_langgraph
class TestAnswerBranchDirectNoFiles:
    """Checklist id: direct_no_files — echo/stats → decide prose → finalize."""

    checklist_id = "direct_no_files"

    def test_echo_uses_decide_direct_reply(self):
        reg = SkillRegistry()
        reg.register(_echo_skill())
        agent = ConversationalAgent(
            _scripted_chat(
                [
                    json.dumps({"tool": "echo", "args": {"v": "pong"}}),
                    "pong from graph",
                ]
            ),
            skills=reg,
        )
        res = agent.chat("echo please")
        assert agent.last_backend == "langgraph"
        assert res.reply == "pong from graph"
        assert res.tool_calls[0]["tool"] == "echo"
        non_system = [m for m in agent.memory.messages() if m["role"] != "system"]
        assert [m["role"] for m in non_system] == ["user", "assistant", "tool", "assistant"]
        assert json.loads(non_system[1]["content"]) == {
            "tool": "echo",
            "args": {"v": "pong"},
        }


@pytest.mark.requires_langgraph
class TestAnswerBranchPlainNoTools:
    """Checklist id: plain_no_tools — no skills / no tool loop → plain completion."""

    checklist_id = "plain_no_tools"

    def test_no_skills_uses_plain_completion(self):
        agent = ConversationalAgent(
            lambda _m: "I can search and select photos.",
            memory=ConversationMemory(system_prompt="test"),
            skills=None,
        )
        res = agent.chat("你能做什么")
        assert agent.last_backend == "langgraph"
        assert "search" in res.reply.lower() or "select" in res.reply.lower()
        assert res.tool_calls == []


@pytest.mark.requires_langgraph
class TestSpecialistRetrieveRejectsExport:
    def test_retrieve_specialist_blocks_export(self):
        reg = SkillRegistry()
        reg.register(_search_skill(["drum_01.jpg"]))
        reg.register(_export_skill())
        agent = ConversationalAgent(
            _scripted_chat(
                [
                    json.dumps({"tool": "export_selected", "args": {}}),
                    "本场没有可导出的交片结果。",
                ]
            ),
            memory=ConversationMemory(system_prompt="test"),
            skills=reg,
            wrap_tool_output=False,
        )
        res = agent.chat("找鼓手特写")
        assert agent.last_backend == "langgraph"
        assert res.tool_calls
        assert res.tool_calls[0]["tool"] == "export_selected"
        assert res.tool_calls[0]["ok"] is False
        assert "retrieve" in str(res.tool_calls[0]["metadata"].get("error") or "")
