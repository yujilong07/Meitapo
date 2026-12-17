"""What is sent to the model of a chat: the history, compacted the same way every time (the prompt cache keys on it)."""

from __future__ import annotations

import itertools
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from meitapo.agent import plan as taskplan, workflows
from meitapo.agent.tools import language_reminder, system_prompt
from meitapo.agent.workspace import Policy
from meitapo.app.chat.models import Chat, Message, ToolCall
from meitapo.app.chat.notes import (
    ANNOUNCED,
    COMPACT_STEPS,
    EARLIER_CHARS,
    EARLIER_REPLY,
    EARLIER_REQUEST,
    EARLIER_WORDS,
    GUIDANCE_NOTE,
    NO_STEPS,
    SHORTENED,
)
from meitapo.app.chat.support import _clip


def history(
    chat: Chat, policy: Policy | None, language: str | None = None, about: str = "", scope: str = "", rules: str = ""
) -> list[dict]:
    """The conversation in OpenAI format. Pure function of the stored chat
    (the system prompt names only the home folder, never grants that change
    mid-chat), so the same chat always produces the same prefix and hits the cache.

    Finished tasks are compacted (see `_compact`): on a slow CPU every token of history
    costs time at every step, and a small model takes an old failed attempt's steps and
    errors for the current state. The current task, from the user's last message, is
    sent in full."""
    out: list[dict] = [{"role": "system", "content": system_prompt(policy, language, about, scope, rules)}] if policy else []
    starts = [i for i, m in enumerate(chat.messages) if m.role == "user"]
    current = starts[-1] if starts else 0
    # Everything before the last checkpoint is sent short: earlier tasks clipped, and the
    # current task's steps before it one line each.
    checkpoint = max((i for i, m in enumerate(chat.messages) if m.kind == "checkpoint"), default=-1)
    # The chat works on files (a project's, or its finished tasks called tools): steps are
    # facts worth stating, and the earlier tasks' words go as quotes, not as the model's
    # turns. In a plain chat this turns true once, after the first task that calls a tool,
    # and the earlier tasks are sent in the new form from then on: one prompt the cache
    # misses, per chat. Deciding per task would keep the cache but leave words that
    # narrated work with no call as the model's own turns for good (decision 38).
    works = bool(chat.project) or any(m.tool_calls for m in chat.messages[:current])
    for begin, end in itertools.pairwise(starts):
        task = chat.messages[begin:end]
        out += _compact(task, language, short=begin < checkpoint, first=begin == starts[0], works=works)
    task = chat.messages[current:]
    cut = checkpoint - current if checkpoint > current else 0
    if cut:
        out += _shortened(task[:cut], language)
    for m in task[cut:]:
        if m.kind == "checkpoint":
            continue  # said in the shortened part
        if m.role in ("user", "note"):
            if m.content:  # an empty diagnosis (the model found no fix) says nothing
                out.append(_user_entry(m, language) if m.role == "user" else {"role": "user", "content": m.content})
            continue
        if m.repeat:
            continue
        if m.detail.get("announced") and not m.tool_calls:
            continue  # words that said the work goes on and did none: the push after it says so
        if not m.content and not m.tool_calls:
            continue  # an answer that never started
        entry: dict = {"role": "assistant", "content": m.content}
        finished = [c for c in m.tool_calls if c.status != "running"]
        if finished:
            entry["tool_calls"] = [
                {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": _sendable(c.arguments)}}
                for c in finished
            ]
        out.append(entry)
        out += [{"role": "tool", "tool_call_id": c.id, "content": c.output} for c in finished]
    return out


def _user_entry(m: Message, language: str | None) -> dict:
    reminder = language_reminder(language, m.content)
    # Derive the same compact workflow for every occurrence of this request. This keeps
    # history deterministic for prompt caching while giving small models task-shaped steps.
    notes = [workflows.guidance(m.content)]
    if reminder:
        notes.append(reminder)
    # Marked as the app's: sent bare after the request, it read as the user's words, and
    # models said it back as their answer ("I will work in change mode, following your
    # algorithm": Gemma 4 12B and Qwen3 1.7B on ask-vague).
    return {"role": "user", "content": f"{m.content}\n\n{GUIDANCE_NOTE.format(notes=' '.join(notes))}"}


def _compact(
    task: list[Message], language: str | None, short: bool = False, first: bool = False, works: bool = False
) -> list[dict]:
    """A finished task, short: the request, one line of the steps taken (what, on what,
    how it ended; outputs left out: the model reads a file again if it needs it), and
    the model's last words: its answer. Not the words between its steps ("I am writing
    the services now."): sent back without the calls they came with, they read as turns
    where saying the work was doing it, and the model goes on in that way (DeskFlow:
    "(Writing app/core/config.py)" and no call). `short`: behind a checkpoint, the
    request (unless it is the chat's `first`) and the words clipped. `works`: the chat
    works on files, so a task that called nothing is said to have called nothing (its
    words may say it wrote files), and its words go into that note as a quote, not as
    a turn of the model's: DeskFlow's history held twelve turns of the model's, one with
    a call and eleven of words ("*(Виконую запис rules.py)*", "Продовжую виконання."),
    and Gemma 4 12B, seeing itself as a narrator, went on narrating. Claude Code's
    compaction, too, sends the past as facts, not as the model's turns. Depends on the
    task alone, so it is the same text every time."""
    request = task[0]
    if short and not first:
        request = request.model_copy(update={"content": _clip(request.content, EARLIER_REQUEST)})
    out = [_user_entry(request, language)]
    calls = [c for m in task[1:] if m.role == "assistant" and not m.repeat for c in m.tool_calls if c.status != "running"]
    hint = next((m.content for m in reversed(task) if m.kind == "run_hint" and m.content), "")
    facts = []
    if calls or hint:
        steps = "; ".join(_step(c) for c in calls[:COMPACT_STEPS])
        more = f"; and {len(calls) - COMPACT_STEPS} more" if len(calls) > COMPACT_STEPS else ""
        line = f"[Meitapo] Steps taken for that request: {steps}{more}." if calls else ""
        written = _written(calls) if more else []
        if written:  # every file it wrote is named, so none is taken as never written
            line += f" Files it wrote: {', '.join(written)}."
        facts += [part for part in (line, hint) if part]
    elif works:
        facts.append(NO_STEPS)
    last = next((m for m in reversed(task[1:]) if m.role == "assistant" and not m.repeat and m.content.strip()), None)
    words = last.content.strip() if last is not None else ""
    words = _clip(words, EARLIER_WORDS) if short else words
    if last is not None and last.detail.get("announced"):
        facts.append(ANNOUNCED)
    elif words and works:
        facts.append(EARLIER_REPLY.format(words=words))
    if facts:
        out.append({"role": "user", "content": "\n".join(facts) if works else " ".join(facts)})
    if words and not works and not (last is not None and last.detail.get("announced")):
        out.append({"role": "assistant", "content": words})
    return out


def _sendable(arguments: str) -> str:
    """A call's arguments as the server can read them back. A call cut off at the end of
    the context has broken JSON, and llama-server answers a history holding it with HTTP
    500; it is sent as its path alone (or nothing), its result saying why it was not run."""
    try:
        if isinstance(json.loads(arguments or "{}"), dict):
            return arguments or "{}"
    except ValueError:
        pass
    found = re.search(r'"path"\s*:\s*"([^"\\]*)"', arguments or "")
    return json.dumps({"path": found.group(1)} if found else {}, ensure_ascii=False)


def _written(calls: list[ToolCall]) -> list[str]:
    """The files the calls wrote or changed, each once, in order."""
    paths = []
    for c in calls:
        if c.change is None or c.change.status != "applied":
            continue
        try:
            path = json.loads(c.arguments or "{}").get("path")
        except (ValueError, AttributeError):
            path = None
        if isinstance(path, str) and path not in paths:
            paths.append(path)
    return paths


def _shortened(task: list[Message], language: str | None) -> list[dict]:
    """The current task up to a checkpoint: the request whole, every step in one line (the
    files written are named, so the model knows what exists), and its latest words (its
    plan of what comes next). The same text at every step until the next checkpoint."""
    out = [_user_entry(task[0], language)]
    calls = [c for m in task[1:] if m.role == "assistant" and not m.repeat for c in m.tool_calls if c.status != "running"]
    steps = "; ".join(_step(c) for c in calls) or "none"
    content = f"{SHORTENED}\nSteps so far: {steps}."
    plan = taskplan.latest(task)
    if plan:  # the checklist survives: the model goes on from it, not from its memory of it
        content += f"\nYour plan as it stood:\n{taskplan.render(plan)}"
    out.append({"role": "user", "content": content})
    words = [
        m.content.strip() for m in task[1:]
        if m.role == "assistant" and not m.repeat and not m.detail.get("announced") and m.content.strip()
    ]  # fmt: skip
    if words:
        out.append({"role": "assistant", "content": _clip(words[-1], EARLIER_CHARS)})
    return out


def _step(call: ToolCall) -> str:
    """One step in a few words: `run_command make test -> exit 2`."""
    if call.name == taskplan.TOOL:
        try:
            steps = taskplan.parse(call.arguments)[0]
        except taskplan.PlanError:
            return f"{call.name} -> failed"
        return f"{call.name} {sum(s.status == 'done' for s in steps)}/{len(steps)} done"
    try:
        args = json.loads(call.arguments or "{}")
    except ValueError:
        args = {}
    if not isinstance(args, dict):
        args = {}
    keys = ("command", "path", "pattern", "text", "query", "url", "request", "question")
    target = next((str(args[k]) for k in keys if args.get(k)), "")
    target = " ".join(target.split())
    target = f" {target[:80]}{'…' if len(target) > 80 else ''}" if target else ""
    if call.status == "rejected":
        end = " -> not allowed"
    elif call.command is not None and call.command.exit_code not in (None, 0):
        end = f" -> exit {call.command.exit_code}"
    elif call.status == "error":
        end = " -> failed"
    elif call.change is not None:
        end = f" -> {call.change.status}"
    else:
        end = ""
    return f"{call.name}{target}{end}"


@dataclass
class _Earlier:
    """What a resumed task did before it stopped (ChatService._earlier_work)."""

    acted: bool = False  # the model made a call of its own
    worked: bool = False  # a file changed or a command ran
    repro: tuple[Path, str] | None = None  # a repair's folder and the command that shows the problem
    checks: dict[str, list[str]] = field(default_factory=dict)  # check lines the repair points at
    handoffs: int = 0
    reviews: int = 0
    end_rounds: int = 0  # times the user's end hooks sent the task back
