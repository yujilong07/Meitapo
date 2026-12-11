"""The model's plan for a task with several parts: a checklist with a status per step, as
Claude Code's TodoWrite and Codex's update_plan keep one.

A long request (DeskFlow: nine deliverables) went in circles: at every "continue" the
model decided again what to do, redid parts that were done and left others. The plan is
the state that survives: the model writes it with `update_plan` (the whole list each
time), the app keeps the latest one, shows it again where the history is shortened and
at the start of the next task, and does not let the task end with steps still open
without a word on why (app/chat.py).

Pure: the plan is read from the chat's tool calls, never stored apart from them, so the
same chat always gives the same plan and the same prompt.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from collections.abc import Iterable
from typing import Protocol

TOOL = "update_plan"
MAX_STEPS = 40
STEP_CHARS = 200
STATUSES = ("pending", "in_progress", "done")
# What models write instead (Claude Code says "completed", others "todo", "in progress").
_SYNONYMS = {
    "completed": "done", "complete": "done", "finished": "done", "ok": "done",
    "in progress": "in_progress", "in-progress": "in_progress", "active": "in_progress", "doing": "in_progress",
    "todo": "pending", "to do": "pending", "not started": "pending", "open": "pending",
}  # fmt: skip
MARKS = {"pending": "[ ]", "in_progress": "[>]", "done": "[x]"}

SPEC = {
    "type": "function",
    "function": {
        "name": TOOL,
        "description": (
            "Keep a plan for work with several parts: the whole list of steps each time, each with its "
            "status. One step in_progress at a time; mark a step done as soon as it is done. The plan is "
            "shown to you again when the conversation is shortened."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "plan": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "step": {"type": "string"},
                            "status": {"type": "string", "enum": list(STATUSES)},
                        },
                        "required": ["step", "status"],
                    },
                }
            },
            "required": ["plan"],
        },
    },
}


@dataclass(frozen=True)
class Step:
    step: str
    status: str  # one of STATUSES


class PlanError(ValueError):
    pass


def parse(arguments: str) -> tuple[list[Step], list[str]]:
    """The plan a call gives, and what the app changed in it (said back to the model).
    Raises PlanError when there is no usable plan."""
    try:
        data = json.loads(arguments or "{}")
    except ValueError:
        raise PlanError("the arguments are not JSON") from None
    items = data.get("plan") if isinstance(data, dict) else None
    if isinstance(items, str):  # a plan sent as a JSON string inside the JSON
        try:
            items = json.loads(items)
        except ValueError:
            items = None
    if not isinstance(items, list) or not items:
        raise PlanError('no steps: give "plan" as a list of {"step": ..., "status": ...}')
    steps: list[Step] = []
    changed: list[str] = []
    for item in items[:MAX_STEPS]:
        if not isinstance(item, dict):
            continue
        text = " ".join(str(item.get("step") or "").split())
        if not text:
            continue
        status = str(item.get("status") or "pending").strip().lower()
        status = _SYNONYMS.get(status, status)
        if status not in STATUSES:
            changed.append(f'"{status}" is not a status, taken as pending: {text[:60]}')
            status = "pending"
        steps.append(Step(text[:STEP_CHARS], status))
    if not steps:
        raise PlanError('no steps: give "plan" as a list of {"step": ..., "status": ...}')
    if len(items) > MAX_STEPS:
        changed.append(f"only the first {MAX_STEPS} steps are kept")
    active = [i for i, s in enumerate(steps) if s.status == "in_progress"]
    for i in active[1:]:
        steps[i] = Step(steps[i].step, "pending")
    if len(active) > 1:
        changed.append("one step in_progress at a time: the later ones are pending")
    return steps, changed


def render(steps: list[Step], open_only: bool = False) -> str:
    """The plan as the model reads it: one numbered line per step (`open_only`: the steps
    not done, with their numbers in the whole plan)."""
    return "\n".join(
        f"{n}. {MARKS[s.status]} {s.step}" for n, s in enumerate(steps, 1) if not (open_only and s.status == "done")
    )


def result(steps: list[Step], changed: list[str]) -> str:
    """What the model is told after an update: the plan as kept, and what was changed."""
    done = sum(s.status == "done" for s in steps)
    head = f"Plan updated ({done} of {len(steps)} done):"
    notes = "".join(f"\nNote: {c}." for c in changed)
    return f"{head}\n{render(steps)}{notes}"


def open_steps(steps: list[Step]) -> list[Step]:
    return [s for s in steps if s.status != "done"]


class _Call(Protocol):
    name: str
    arguments: str
    status: str


class _Message(Protocol):
    tool_calls: list


def latest(messages: Iterable[_Message]) -> list[Step] | None:
    """The plan the last successful update_plan call in `messages` left, or None."""
    found = None
    for m in messages:
        for call in getattr(m, "tool_calls", None) or []:
            if call.name == TOOL and call.status == "done":
                try:
                    found = parse(call.arguments)[0]
                except PlanError:
                    continue
    return found


def view(steps: list[Step]) -> str:
    """For the interface (a note's detail): the plan as JSON."""
    return json.dumps([{"step": s.step, "status": s.status} for s in steps], ensure_ascii=False)
