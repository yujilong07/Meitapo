"""The model's task plan (agent/plan.py): read leniently, kept strictly."""

from __future__ import annotations

import json

import pytest

from meitapo.agent import plan
from meitapo.app.chat import Message, ToolCall


def _args(*steps: tuple[str, str]) -> str:
    return json.dumps({"plan": [{"step": s, "status": st} for s, st in steps]})


def test_a_plan_is_kept_as_written():
    steps, changed = plan.parse(_args(("Write the models", "done"), ("Write the API", "in_progress"), ("Tests", "pending")))
    assert [s.status for s in steps] == ["done", "in_progress", "pending"] and changed == []
    assert plan.render(steps) == "1. [x] Write the models\n2. [>] Write the API\n3. [ ] Tests"
    assert plan.render(steps, open_only=True) == "2. [>] Write the API\n3. [ ] Tests"


def test_the_words_models_use_for_a_status_are_read():
    steps, changed = plan.parse(_args(("a", "completed"), ("b", "In Progress"), ("c", "todo")))
    assert [s.status for s in steps] == ["done", "in_progress", "pending"] and changed == []


def test_one_step_in_progress_at_a_time_and_unknown_statuses_said():
    steps, changed = plan.parse(_args(("a", "in_progress"), ("b", "in_progress"), ("c", "blocked")))
    assert [s.status for s in steps] == ["in_progress", "pending", "pending"]
    assert any("one step in_progress" in c for c in changed) and any('"blocked" is not a status' in c for c in changed)
    assert "Note: one step in_progress at a time" in plan.result(steps, changed)


def test_a_plan_sent_as_a_string_inside_the_json_is_read():
    inner = json.dumps([{"step": "a", "status": "done"}])
    assert plan.parse(json.dumps({"plan": inner}))[0] == [plan.Step("a", "done")]


@pytest.mark.parametrize("arguments", ["{", "{}", '{"plan": []}', '{"plan": [{"step": " "}]}', '{"plan": "nope"}'])
def test_no_usable_plan_is_an_error_that_says_the_form(arguments: str):
    with pytest.raises(plan.PlanError, match=r'"plan" as a list|not JSON'):
        plan.parse(arguments)


def test_long_plans_and_steps_are_capped():
    steps, changed = plan.parse(_args(*[("x" * 500, "pending")] * (plan.MAX_STEPS + 5)))
    assert len(steps) == plan.MAX_STEPS and len(steps[0].step) == plan.STEP_CHARS
    assert any(f"first {plan.MAX_STEPS} steps" in c for c in changed)


def test_the_plan_is_the_last_update_that_went_through():
    first = ToolCall(id="1", name=plan.TOOL, arguments=_args(("a", "pending")), status="done")
    refused = ToolCall(id="2", name=plan.TOOL, arguments=_args(("b", "pending")), status="error")
    broken = ToolCall(id="3", name=plan.TOOL, arguments="{", status="done")
    messages = [Message(role="assistant", tool_calls=[first]), Message(role="assistant", tool_calls=[refused, broken])]
    assert plan.latest(messages) == [plan.Step("a", "pending")]
    assert plan.latest([Message(role="user", content="hi")]) is None
