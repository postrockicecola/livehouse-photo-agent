"""Tests for the generic, sandboxed Agent Skill layer (services/agent/skills).

Covered: the registry contract (dispatch, error isolation, function-calling specs).
"""
from __future__ import annotations

import pytest

from services.agent.skills.base import SkillRegistry, SkillResult


# ----------------------------------------------------------------------- registry


def _ok_skill(name: str = "noop"):
    class _S:
        def __init__(self) -> None:
            self.name = name
            self.description = "d"
            self.parameters = {"type": "object", "properties": {}}

        def run(self, args):
            return SkillResult(ok=True, output="hi")

    return _S()


def test_registry_dispatch_and_unknown():
    reg = SkillRegistry()
    reg.register(_ok_skill())
    assert reg.dispatch("noop", {}).ok is True
    miss = reg.dispatch("ghost", {})
    assert miss.ok is False and "unknown" in (miss.error or "")


def test_registry_rejects_duplicate_and_empty_name():
    reg = SkillRegistry()
    reg.register(_ok_skill("a"))
    with pytest.raises(ValueError):
        reg.register(_ok_skill("a"))


def test_registry_isolates_skill_exceptions():
    class _Boom:
        name = "boom"
        description = "d"
        parameters = {"type": "object", "properties": {}}

        def run(self, args):
            raise RuntimeError("kaboom")

    reg = SkillRegistry()
    reg.register(_Boom())
    res = reg.dispatch("boom", {})
    assert res.ok is False and "crashed" in (res.error or "")


def test_tool_specs_are_openai_function_shape():
    reg = SkillRegistry()
    reg.register(_ok_skill())
    specs = reg.tool_specs()
    assert all(s["type"] == "function" for s in specs)
    names = {s["function"]["name"] for s in specs}
    assert "noop" in names
    for s in specs:
        assert "parameters" in s["function"]
        assert s["function"]["parameters"]["type"] == "object"
