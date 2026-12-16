"""Chats: history that persists between launches, streaming answers, and the
agent loop that lets the model use tools on the folders the user shared.

Every request sends the whole conversation, unchanged, followed by what is
new. llama-server then finds the shared prefix in its prompt cache and
processes only the new tokens — on a slow CPU, seconds instead of minutes.
So within a task history is append-only: messages are never rewritten, and a tool
result is added after the call, never edited into it. Finished tasks before the
current one are sent compacted (the request, one line of the steps taken, the final
words), the same way every time: a new message costs the cache once, not every step.

One user message can take several model calls:
    model answers ──► calls tools? ──no──► done
                          │yes
                          ▼
    reads in trusted folders run at once; other reads ask for folder access,
    writes show a diff, commands show the command — each waits for the user
                          │
                          └──► results appended ──► model continues
"""

from __future__ import annotations

import asyncio
import builtins
import hashlib
import itertools
import json
import logging
import re
import shlex
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Sequence
from contextlib import AbstractContextManager, nullcontext, suppress
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePath
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field

from meitapo.agent.changes import Change, ChangeError, ChangeLog, ChangeView
from meitapo.agent.loops import repeating
from meitapo.agent.changes import view as _view
from meitapo.agent import facts, guided, instructions, serving, skills, structured, supervisor, toolchains, trial, web, workflows
from meitapo.agent import codecheck, guard, mcp, permissions, sandbox
from meitapo.agent import issue_draft, launch
from meitapo.files import write_whole
from meitapo.github import pull as pull_git
from meitapo.agent import split as feature_split
from meitapo.agent import hooks as userhooks
from meitapo.agent import contract as taskcontract
from meitapo.agent import plan as taskplan
from meitapo.agent.tools import (
    CONTROL_TOOLS,
    TOOL_SPECS,
    Command,
    LANGUAGE_REMINDERS,
    LANGUAGES,
    STEP_SPECS,
    Toolbox,
    applied_message,
    language_reminder,
    run_command,
    system_prompt,
)
from meitapo.agent.workspace import PathError, Policy
from meitapo.app.events import EventBus
from meitapo.app.reviewer import Helper, ReviewerError
from meitapo.app import project_files
from meitapo.app import projects as _projects
from meitapo.app import titles as _titles
from meitapo.app.projects import ProjectError, ProjectStore
from meitapo.app.tasks import Step, Task, TaskStore
from meitapo.errors import Refusal
from meitapo.paths import data_dir

DELTA_INTERVAL = 0.05  # batch streamed text into UI events at most 20 times a second
TITLE_LENGTH = 48
# A task goes on while it makes progress, as Claude Code and Codex work: what stops it is
# no progress (the same step again, failures in a row), never a count of steps. (It was 16:
# a whole project spec ended after 16 steps with "say continue".) This bound only ends a
# loop nobody noticed; past it the model reports what is done and what is left.
log = logging.getLogger(__name__)

MAX_STEPS = 200
# When a step's context passes this share of the model's context, a checkpoint goes into
# the chat: everything before it is sent short (earlier tasks clipped, the task's older
# steps a line each); the request and the latest steps stay whole. One rebuild of the
# prompt cache, not one per step (see `history`).
SHORTEN_AT = 0.7
# A new checkpoint only once this share of the context was added since the last one: when
# what stays whole is itself large, shortening again at every step gains nothing and makes
# the server read the whole prompt again each time (DeskFlow: a checkpoint per step).
SHORTEN_GAIN = 0.2
# Past this share a checkpoint goes in whatever was gained: the next reply needs room (a
# file written whole), or it is cut at the end of the context.
SHORTEN_ALWAYS = 0.85
KEEP_WHOLE = 2  # latest messages of the task kept whole when it is shortened (the rest: a line each)
# Behind a checkpoint, an earlier task's request and last words are clipped to these. The
# chat's first request stays whole: it usually sets the work (a spec).
EARLIER_REQUEST = 1500
NO_STEPS = "[Meitapo] No tool was called for that request: nothing was written or run."
# A finished task whose last reply announced more work and called no tool: its words are
# not sent back (they read as work done), this is.
ANNOUNCED = "[Meitapo] The last reply for that request announced more work and called no tool: that work was not done."
# In a chat that works on files, a finished task's last words, as a quote in its facts.
EARLIER_REPLY = "[Meitapo] The reply that ended it, quoted (only the steps above were done):\n> {words}"
# A call cut off at the end of the context: its arguments are incomplete, so it is not run.
CUT_CALL = (
    "Not run: your reply reached the end of the context before this call was complete, so nothing was done. "
    "A long file is better written as several smaller files."
)
# A command a rule of the user's refuses (agent/permissions.py). A fact and the way on: the
# same command will be refused again, so it never says "try again".
RULE_DENIED = (
    "Not run: the user's rule `{rule}` forbids this command, so it is never run here. Do the step another "
    "way, or say in your answer what you could not do and why."
)
CUT_ROOM = " The earlier steps are shortened now, to make room."  # said only when they were
LOOP_CALL = (
    "Not run: this call's arguments started repeating the same text over and over, so the reply was cut "
    "there and nothing was done. Write each part once."
)
# A streamed text is checked for going round (agent/loops.py) each LOOP_EVERY characters it grows.
LOOP_EVERY = 256
EARLIER_WORDS = 1200
SHORTENED = (
    "[Meitapo] Note from the app: the earlier steps of this task are shortened to one line each to fit your "
    "context. Files are as those steps left them: read a file again before you change it. Go on with the task."
)
REPEAT_PROBE = 80  # characters compared to spot an answer copied from earlier in the chat
# A sentence this long, word for word from an earlier answer, is copied, not said again by
# chance (Qwen3 1.7B ended three answers in a row with the same 115-character sentence).
COPIED_SENTENCE = 60
# The longest last words: a safety net for a model that never stops (loops are cut sooner,
# `_looping`). ~3,000 words; past it the answer is marked cut, never left running.
WORDS_MAX_TOKENS = 4096
# Calls one step may make. Qwen3 1.7B once wrote 725 calls in one step (read_file with
# start_line 1, 2, 3, ...) until the context ran out: 15 minutes for nothing. The stream
# stops at the first call past the limit; the calls before it run.
MAX_STEP_CALLS = 8
MAX_FAILURES = 3  # failed tool calls in a row before the model must answer or ask
MAX_REPEATS = 2  # repeated calls per task before the model must answer or ask (the first
# gets the earlier result back: a model often looks at results again to pick another one)
STUCK = (
    "[Meitapo] Note from the app: {reason}. Do not try the same again. Now either reply in words (say "
    "what you did, what works and what is left) or call ask_user with one precise question. Say only "
    "what the results above show; if a step failed, say that it failed and why."
)
STUCK_FAILURE = "\nThe last failed step gave: {output}"
STUCK_REVIEW = "\nThe last review found: {output}"
# A review that blocks goes back to the model; a new reviewer looks at the result. Rounds
# per task, as Delegatus's default review budget; then the words say what is left.
MAX_REVIEWS = 3
# A program the check could not start: said, so "it works" is never claimed unseen.
UNCHECKED = (
    "[Meitapo] Note from the app: the program was not started: no command to start it is known. Its "
    "dependencies and static checks passed; whether it runs is not checked. Do not say that it runs."
)
UNREACHED = (
    "[Meitapo] Note from the app: the check passes now: the project starts and the pages it opened answer. It did "
    "not make these requests of the report: {requests}. Look at the code that answers them and fix what is wrong there."
)
TRIAL_SKIPPED = (
    "[Meitapo] Note from the app: the trial run was skipped because the project could not be copied safely. "
    "No code was executed, so do not claim the program was run or verified."
)
# A repeated call is not run again; the model gets the earlier result back, so it cannot
# take the refusal itself for a result ("already done above" read as "it worked"). Both say
# why nothing ran and that another call runs: Gemma 4 read the bare refusal of a write as
# "the system blocks writes" and spent the task working around it (adding comments).
REPEATED = (
    "Not run again: this exact call was already made above and nothing it reads has changed since, "
    "so it would give the same. A different call runs as usual. What it gave:\n{earlier}"
)
REPEATED_WRITE = (
    "Not written again: this exact change was already applied above, so {path} holds it now and writing "
    "it again would change nothing. Writing is not blocked: a change with other content is applied as "
    "usual. What the change gave then:\n{earlier}"
)
# An edit that would change the check that failed: refused, with the facts.
CHECK_EDIT = (
    "Not changed: this edit changes the check that failed (`{line}`). Changing a check makes it pass "
    "without fixing anything. The check is right; fix the code it calls so it gives what the check expects."
)
EARLIER_CHARS = 600  # of the earlier result repeated back
# Why the app ends the attempts: the code is data for the UI, the text is for the model.
STUCK_REASONS = {
    "repeat": "the same step was tried again",
    "failures": "several steps in a row failed",
    "step_limit": "the step limit is reached",
    "build_failed": "building the project failed",
    "check_failed": "the check still fails after your own fixes",
    "review_failed": "the review still finds problems after the rounds of fixes it allows",
    "hook_failed": "the user's checks still fail after the rounds of fixes they allow",
}
HOOK_REFUSED = "Not run: {said}\n\nFix what it reports, then run the command again."
HOOK_END = (
    "The work is not finished: the user's checks for the end of a task failed.\n\n{failure}\n\n"
    "Fix what they report. They run again when you finish."
)
# Pushed back to work once per task (kind "push", detail reason): small models take the
# easy way out, asking the user or declaring it done before looking at anything.
PUSHES = {
    "look_first": "you asked the user before looking at what the request names. First use the tools: read "
    "the files, run the command the request names and read its output. Ask the user only for a decision "
    "that the files and commands cannot answer",
    "not_done": "the request asks to fix something, and nothing has been changed or run yet. Run the failing "
    "command, read the error, fix the cause, then run it again. If it truly cannot be fixed, say why",
    "after_failure": "your last step failed, and its result says why. Correct the step and try again (for a "
    "file, use the path and text the result names). Ask the user only for a decision only they can make",
    "ask_where": "the user has not said what to build or where. Call ask_user with one question that gets what "
    "is missing: what the program should do, and in which folder",
    # Short and plain: a small model repeats explanations ("the call was not shown") to the user.
    "words_only": "tools are closed now. Answer the user in plain words, from what the steps above found. "
    "Nothing runs after this answer, so do not say you will check or change something next",
    "copied": "that repeated an earlier answer word for word. Answer the user's last message itself, in new "
    "words",
    # Facts first: the words said the work goes on, and no tool ran, so none was done.
    "goes_on": "your reply says you are going on with the work, but it called no tool, so nothing more was "
    "done. Make the next step now with a tool call (write_file, edit_file, run_command, ...). Reply in words "
    "when the whole request is done; call ask_user only for a decision only the user can make",
    # Facts: the words went round and were cut; nothing was done by them.
    "looped": "your reply went round, repeating the same words, and was cut there; it did nothing. Make the "
    "next step now with a tool call, or answer the user in a few plain words",
    # Facts: the calls its words told of were never made, so what they say came back did not.
    "narrated": "your reply told of tool calls in words and made none: nothing ran, nothing changed, and "
    "no result came back, so what it says happened did not happen. Make the next step now as one real tool "
    "call",
    # Facts: which steps of its plan are open, and that only update_plan changes it (Gemma 4
    # 12B, its last step done, wrote the plan with [x] in words, and it stayed open).
    "plan_open": "your plan has steps not marked done:\n{steps}\nA step that is done is marked done only by "
    "calling update_plan (a plan written in words changes nothing). A step that is not done: do it now with a "
    "tool call. A step that cannot be done: reply in words and say which one and why",
}
# goes_on: again after each step that did something (a long build stops more than once).
PUSH_LIMITS = {
    "look_first": 1, "not_done": 1, "after_failure": 2, "ask_where": 1, "words_only": 1, "copied": 1, "goes_on": 1,
    "looped": 1, "narrated": 1,
}  # fmt: skip
# plan_open: again only after work was done since the last one (a file changed, a command
# ran and did not fail), and at most PLAN_REPORTS times while no step of the plan is marked
# done (a blocked step ends in an honest report, not in reports for ever).
PLAN_REPORTS = 6
PUSH = "[Meitapo] Note from the app: {reason}."
REVIEW_REQUESTS = 8  # the user's requests the reviewer reads: the chat's first and the latest
MAX_LOOKS = 2  # named folders or files the app opens for the model before its first step
# A file that exists is written whole only when its content is in front of the model: read
# in this task (or written by it), unchanged since. As Claude Code requires a read before a
# write. Gemma 4 12B rewrote DeskFlow's files 53 times and read one: each rewrite invented
# new names, broke the files that used the old ones, and those were rewritten in turn.
UNREAD = (
    "Not written: {path} already exists ({lines} lines) and its content now is not in front of you: it was not "
    "read in this task, or it changed since. It defines: {names}. Read it with read_file first; then change what "
    "is needed (edit_file for a part), keeping the names other files use."
)
OUTLINE_CHARS = 4000  # of the project's map shown at a task's start
# A write when the request only asks a question: both its words and its contract say no
# change was asked (Qwen3.5 2B, asked what greet("Оля") returns, edited the function).
NO_CHANGE_ASKED = (
    "Not written: the request asks a question and asks for no change to {path} (the task's contract above). "
    "Answer it in words from what the files show. If a change would help, say which and offer it; the user "
    "decides."
)
WRITES = ("write_file", "edit_file")
# The user changed the task's contract while it ran: said before the next step (the
# contract's step above is not rewritten, so the prompt cache keeps the history).
CONTRACT_EDITED = "[Meitapo] Note from the app: the user changed the task's contract. {contract}"
GUIDANCE_NOTE = "(Meitapo's working note, not part of the request; do not repeat it: {notes})"
# A plan left with open steps by an earlier task: shown when the next request starts, so a
# "continue" goes on from it instead of deciding the work again (DeskFlow went in circles).
PLAN_CARRIED = (
    "[Meitapo] Note from the app: the plan from earlier in this chat, as it was left:\n{plan}\n"
    "If this request goes on with that work, start from the first step not done and keep the plan up to date "
    "with update_plan. If it is a new request, make a new plan when it has several parts."
)
# Plan updates in a row with no other step between: a model that plans instead of working.
PLAN_UPDATES = 2
PLAN_IDLE = "Not updated: the plan was just updated, and no other step was made since. {next}"
PLAN_NEXT = "Make its next step now with a tool call: {step}"
PLAN_ALL_DONE = "Every step in it is done: if the whole request is done, reply in words."
COMPACT_STEPS = 12  # steps listed for a finished task in the history
MAX_HANDOFFS = 2  # times an unsolved check goes back to the model per task
HANDOFF = (
    "[Meitapo] Note from the app: the automatic check could not finish the job ({reason}). The last "
    "check was `{command}`:\n{output}\nWork it out yourself with the tools: read the files the error "
    "names, run commands to test ideas, fix the cause with edit_file, then run `{command}` again. When it "
    "passes, reply in words; if you cannot fix it, say what is left, or call ask_user."
)
# A server is not the model's to start: run_command ends with everything it started, and the app's check is no
# tool of the model's. A 9B model ran the check's command with its {port} three times, then started servers
# that hung until the time was up, and tried to call the check.
HANDOFF_SERVER = (
    "[Meitapo] Note from the app: the automatic check could not finish the job ({reason}). The check starts the "
    "program (`{command}`) and uses it as its user would:\n{output}\nWork it out with the tools: read the files "
    "the error names and fix the cause with edit_file. Do not start the program yourself: run_command cannot "
    "leave a server running, and there is no tool for the check. When the code is changed, reply in words: "
    "Meitapo then starts it and checks again. If you cannot fix it, say what is left, or call ask_user."
)
HANDOFF_REASONS = {
    "same_failure": "the same failure came back after a fix",
    "out_of_rounds": "it ran out of attempts",
    "no_fix": "the model proposed no fix that could be applied",
    "no_change": "the proposed fix would not change anything",
    "check_edit": "the proposed fix changed the check that failed instead of the code it checks",
    "reverts": "the proposed fix only undid an earlier one",
}
NUDGE = (
    "[Meitapo] Note from the app: your reply began like an answer to an earlier request, so it was "
    "stopped. In this chat you can use tools on the user's files and run commands (each one the user "
    "approves). Do the user's last request now."
)
# Said of a command that was running when Meitapo closed: it ran, maybe in part.
INTERRUPTED_RUNNING = (
    "Interrupted while it ran: Meitapo was closed. Its effects may be partial; check the state before going on."
)
# What the model reads when the user said no: the fact, and the move that is left (a small
# model asked for the same again, or said in words that it would ask: Qwen3 1.7B). Answering
# comes first: told to "do the parts that do not need it", Qwen3 1.7B said back "I will
# proceed with the parts..." and called nothing.
NOT_ALLOWED = (
    "The user did not allow {what}. Asking again, or getting the same by another tool, path or "
    "command, will not change that. Answer from what you know and the steps above, and say what "
    "you could not do; only if the rest of the task does not need it, make its next step with a "
    "tool call instead."
)


def _not_allowed(what: str) -> str:
    return NOT_ALLOWED.format(what=what)


STOP_WAIT = 2.0  # seconds a stopped command gets to hand over its last output
RESTART_POLL = 0.1  # seconds between looks at whether the model started again (decision 70)
# A task goes on where it stopped (ChatService.resume): the note before its next step says
# what happened, by what stopped it. Facts only: the calls above say what was done.
RESUMED = {
    "stopped": "The user stopped this task here and now asked to go on with it. Continue the task from where it stopped.",
    "interrupted": "Meitapo was closed while this task ran and is open again. Continue the task from where it stopped.",
    # Why it was started again (the sleep, the GPU) is the user's to read, not the model's:
    # told, Qwen3 1.7B wrote about resuming training after sleep instead of the story it
    # was asked for (decision 70).
    "slept": "[Meitapo] Note from the app: the work above was cut off when the model was started again. "
    "Continue the task from where it stopped.",
}
# What a call cut short by a stop says, by who stopped it: never "the user" when they did not.
STOPPED = {
    "user": "The user stopped the task.",
    # The reason is the user's, on the card (`stopped_by`); told it, the model writes about it.
    "slept": "The task was stopped here.",
}
# Asked once a chat's first request is done (ChatService._name), after the same history,
# so the prompt cache holds: only this note and the name are new tokens.
NAME_ASK = (
    "[Meitapo] Note from the app: the user's list of tasks needs a short name for this conversation. "
    "Their request was: «{request}». Reply with the name only: 2 to 6 words in the language of the "
    "request, saying what it asks for. No label, no quotes, no full stop, no tools."
)
NAME_REQUEST_CHARS = 300  # of the request, quoted in NAME_ASK (the model names it, not its answer)
# Room for a name as long as a title is kept, at a token per character (the worst
# tokenizers on Cyrillic); a reply cut at the limit is not taken.
NAME_TOKENS = TITLE_LENGTH + 16
# Times a task that Meitapo's closing interrupted goes on by itself when Meitapo opens again.
# Bounded: a task that makes the app close (it runs out of memory) must not start forever.
AUTO_RESUMES = 2


def _now() -> float:
    return time.time()


def _id() -> str:
    return uuid.uuid4().hex[:12]


def title_of(text: str, limit: int = TITLE_LENGTH) -> str:
    """The name a chat gets from its first request (app/titles.py)."""
    return _titles.title_of(text, limit)


class Stats(BaseModel):
    prompt_tokens: int = 0  # processed for this answer
    cached_tokens: int = 0  # reused from the prompt cache
    generated_tokens: int = 0
    prefill_tps: float | None = None
    decode_tps: float | None = None
    context_used: int = 0  # tokens in the context after this answer


class AccessView(BaseModel):
    """A folder the model wants to read."""

    folder: str
    allow_always: bool
    status: Literal["pending", "once", "always", "denied"] = "pending"


class CommandView(BaseModel):
    command: str
    cwd: str
    # stopped: by the user; interrupted: Meitapo closed while it ran
    status: Literal["pending", "running", "done", "rejected", "timeout", "stopped", "interrupted"] = "pending"
    exit_code: int | None = None
    output: str = ""
    rules: list[str] = []  # the user's rules that allowed it, or the one that refused it
    # While it waits: the rules "always allow" would keep (agent/permissions.py), and where
    # each counts (shown; "" for everywhere).
    suggest: list[str] = []
    scopes: list[str] = []
    seconds: float | None = None  # how long it ran
    # "on": it runs in a sandbox (agent/sandbox.py); "off": without one, and sandbox_code says
    # why (the Note's code: sandbox.missing, sandbox.failed). Known from the card's first state.
    sandbox: Literal["", "on", "off"] = ""
    sandbox_code: str = ""
    # The risks the guard found in its words (agent/guard.py): such a command is asked every time.
    risks: list[str] = []


class McpView(BaseModel):
    """A call to a tool of an MCP server the user added (agent/mcp.py)."""

    server: str
    tool: str  # its name on the server
    status: Literal["pending", "running", "done", "rejected", "error"] = "pending"
    allowed: bool = False  # run without asking: the user allowed this tool "always"


class WebView(BaseModel):
    """A search or page read: what goes out to the internet."""

    kind: Literal["search", "page"]
    target: str  # the query or the address
    status: Literal["pending", "running", "done", "rejected", "error"] = "pending"


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: str = ""  # JSON, as the model wrote it
    status: Literal["running", "awaiting", "done", "error", "rejected"] = "running"
    output: str = ""  # what the model reads as the result
    change: ChangeView | None = None
    access: AccessView | None = None
    command: CommandView | None = None
    web: WebView | None = None
    mcp: McpView | None = None
    # For the interface, as the app read the call: "plan" (update_plan): the plan as kept, JSON.
    detail: dict[str, str] = {}
    counts: dict[str, int] = {}  # what a read or a search found (lines, entries, matches, files)
    # Who let it happen, when someone had to: "once" (the user, this time), "task" (the user
    # allowed everything in this task), "always" (a folder trusted, a tool or a rule kept
    # with this approval), "folder" (a write in a folder the user trusts to change at once).
    # A command a rule allowed says so in CommandView.rules, an MCP tool in McpView.allowed.
    approved: Literal["", "once", "task", "always", "folder"] = ""
    app: bool = False  # Meitapo made it itself (a look, a planned write, a trial run), not the model


# "rule": approve, and keep the command's suggested rules (CommandView.suggest).
Decision = Literal["approve", "reject", "always", "rule"]


class Message(BaseModel):
    id: str = Field(default_factory=_id)
    role: Literal["user", "assistant", "note"]  # note: the app's own message to the model
    content: str = ""
    reasoning: str = ""  # a thinking model's reasoning, shown folded
    tool_calls: list[ToolCall] = []
    status: Literal["done", "streaming", "stopped", "error"] = "done"
    repeat: bool = False  # cut off: it copied an earlier answer; left out of the history
    kind: str = ""  # for notes: "" (a reminder to the model), "diagnosis" (shown with its text)
    # "import_fix" (Meitapo corrected an import itself), "run_hint" (how to start the app)
    # or "unchecked" (the program could not be started); the UI words these itself. For an assistant message: "question" (it asks
    # the user, who can pick one of `options`) or "no_answer" (the model said nothing).
    detail: dict[str, str] = {}
    options: list[str] = []
    error: str | None = None
    stats: Stats | None = None
    created: float = Field(default_factory=_now)


@dataclass
class CheckResult:
    """How a project check ended. `problem` is why it stopped unsolved ("" when it passed,
    there was nothing to run, or the user said no); `command` and `output` are the last
    failure, for whoever takes over."""

    answer: Message  # the message the last steps went into
    problem: str = ""
    command: str = ""
    output: str = ""
    reached: frozenset[str] | None = None  # the requests a passing trial made; None: no trial passed
    server: bool = False  # the failure is of a server the check started


class Chat(BaseModel):
    id: str = Field(default_factory=_id)
    title: str = ""
    # Who named it: its first request (to start with), the model once that request is done
    # (ChatService._name), or the user (rename), whose name is never replaced.
    named: Literal["request", "model", "user"] = "request"
    messages: list[Message] = []
    created: float = Field(default_factory=_now)
    updated: float = Field(default_factory=_now)
    project: str = ""  # the project it belongs to (app/projects.py), "" for a chat of its own
    feature: str = ""  # the feature of that project it is the chat of, if any

    def summary(self) -> dict:
        return {
            "id": self.id, "title": self.title, "updated": self.updated, "messages": len(self.messages),
            "project": self.project, "feature": self.feature,
        }  # fmt: skip


class ChatError(Refusal):
    pass


class _Repeat(Exception):
    """The answer being streamed copies an earlier one."""


class _Looped(Exception):
    """The answer being streamed started saying the same again (cut, kept up to there)."""


class _Narrated(Exception):
    """The answer being streamed tells of tool calls it does not make (cut before them)."""


class _TooManyCalls(Exception):
    """The step being streamed went past MAX_STEP_CALLS calls (cut; the calls before run)."""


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


@dataclass(frozen=True)
class PreviewTarget:
    """What the preview of a project needs (decision 101): where it is and the sandbox its command runs in."""

    title: str
    folder: Path
    shown: str  # how the user knows the folder (~/shop)
    confinement: sandbox.Confinement | None
    sandbox_code: str  # why there is no sandbox, when there is none
    worked: str = ""  # the start command that served the project before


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


class ChatService:
    def __init__(
        self,
        bus: EventBus,
        base_url: Callable[[], str | None],
        root: Path | None = None,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
        policy: Callable[[], Policy] | None = None,
        trust: Callable[[Path], None] = lambda folder: None,
        language: str | None = None,
        changes: ChangeLog | None = None,
        auto_decide: Callable[[ToolCall], Decision] | None = None,
        web_client: Callable[[], httpx.Client] | None = None,
        search_key: Callable[[], str] = lambda: "",
        about: Callable[[], str] = lambda: "",
        tasks: TaskStore | None = None,
        projects: ProjectStore | None = None,
        user_instructions: Callable[[], str] = lambda: "",
        context: Callable[[], int] = lambda: 0,
        supervise: bool = False,
        command_rules: Callable[[], Sequence[permissions.CommandRule]] = lambda: (),
        hooks: Callable[[], Sequence[userhooks.Hook]] = lambda: (),
        keep_rules: Callable[[Sequence[permissions.CommandRule]], None] = lambda rules: None,
        mcp_hub: mcp.McpHub | None = None,
        keep_mcp_tool: Callable[[str, str], None] = lambda server, tool: None,
        resume_interrupted: bool = False,
        name_chats: bool = False,
        reviewer: Callable[[], AbstractContextManager[Helper | None]] | None = None,
        sandbox_probe: Callable[[], sandbox.Probe] | None = None,
    ) -> None:
        self.bus = bus
        self._base_url = base_url  # the model server, or None while it is not ready
        # Whether commands can run in a sandbox (agent/sandbox.py); the default looks the probe up
        # when it is needed (tests replace it).
        self._probe_sandbox = sandbox_probe or (lambda: sandbox.probe())
        self._sandbox_found: sandbox.Probe | None = None  # probed once, at the first command
        self.root = root or data_dir() / "chats"
        self._client_factory = client_factory or (lambda: httpx.AsyncClient(timeout=httpx.Timeout(10.0, read=None)))
        self._policy = policy  # None: no tools at all
        self._trust = trust  # remember a folder the user allowed "always"
        self._command_rules = command_rules  # the user's rules for commands, read at each command
        self._hooks = hooks  # the user's checks at points of the work (agent/hooks.py), read each time
        self._keep_rules = keep_rules  # remember rules the user made from a command card
        self._mcp_hub = mcp_hub  # the MCP servers the user added (agent/mcp.py)
        self._keep_mcp_tool = keep_mcp_tool  # remember a tool the user allowed "always"
        # chat id -> the MCP tools its task was started with, by the name the model calls:
        # the same set for the whole task (the tools are in the prompt the cache keys on).
        self._mcp: dict[str, dict[str, mcp.McpTool]] = {}
        self._language = language  # the language answers should be in
        self._about = about  # facts about the running model, for the model itself
        self._user_instructions = user_instructions  # the user's own instructions (settings)
        self._context = context  # the running model's context size in tokens (0: unknown)
        self._rules: dict[str, str] = {}  # chat id -> instructions read when its task started
        # chat id -> files whose content the model has in front of it (path -> digest): read
        # or written in this task, since its last checkpoint (see UNREAD).
        self._seen: dict[str, dict[Path, str]] = {}
        self._starts: dict[str, Path] = {}  # chat id -> where its task's relative paths start (Policy.start)
        # chat id -> its task's contract (agent/contract.py); None: asked, and none came back
        self._contracts: dict[str, taskcontract.Contract | None] = {}
        self._contract_edits: dict[str, taskcontract.Contract] = {}  # chat id -> edited, not yet said
        self._supervise_on = supervise  # review the work of tasks that change code (agent/supervisor.py)
        # A stronger model for that review, started for it (app/reviewer.py); None or a
        # session that gives None: the main model reviews with a fresh context.
        self._reviewer = reviewer
        self._granted: dict[str, set[Path]] = {}  # chat id -> folders allowed once
        self.changes = changes or ChangeLog()
        self._chats: dict[str, Chat] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        # Deleted while a task ran: its cancelled task's cleanup must not write it back
        # (a deleted chat came back on the next launch).
        self._deleted: set[str] = set()
        self._approvals: dict[str, asyncio.Future[Decision]] = {}  # tool call id -> user's decision
        self._auto_approve: set[str] = set()  # chats where the user allowed everything for this task
        # Decides requests without a person: only for unattended evaluation runs (meitapo
        # eval), which confine it to their own folder. The app never sets it.
        self._auto_decide = auto_decide
        # Searches and pages; redirects are followed by hand, each hop checked (agent/web.py).
        self._web_client = web_client or web.client
        self._search_key = search_key  # read at each search, so a key set in the settings counts at once
        # Every request is a task; one runs at a time, the rest wait in order (app/tasks.py).
        self.tasks = tasks or TaskStore(self.root.parent / "tasks.json")
        # Which list of the tasks is newer, for the window (its state and the events may
        # arrive out of order). Counted from the clock, so a core started again counts on
        # from above the one before it.
        self.tasks_revision = time.time_ns() // 1_000_000
        self._running: Task | None = None
        self._guesses: dict[str, tuple[str, str]] = {}  # project -> (what the model read, the command it said)
        self._guessing: dict[str, asyncio.Task[str]] = {}
        # Projects and their features group chats (app/projects.py).
        self.projects = projects or ProjectStore(self.root.parent / "projects.json")
        self._resumed: dict[str, str] = {}  # task id -> what stopped it, until it goes on
        # The model is started again after the computer slept (runtime "model_restart"):
        # nothing starts until it is ready, and the task it cut short goes on after it.
        self._restarting = False
        self._slept: set[str] = set()  # task ids that go on once the model is back
        self._stopped_by: dict[str, str] = {}  # chat id -> who stopped its task (STOPPED), while it ends
        self._name_chats = name_chats  # the model names a chat after its first request (the app)
        self._naming: set[asyncio.Task[None]] = set()  # kept until done (the loop holds weak refs)
        self._load()
        # The app's own tasks go on after it closed; an eval sitting starts clean (its round
        # shares one tasks.json, and an old scenario must not run in a new one's time).
        if resume_interrupted:
            self._restore()
        self.tasks.interrupted = []
        self._previewed: set[tuple[str, str]] = set()  # preview states already taken into account
        bus.listen("previews", self._on_previews)
        bus.listen("runtime", self._on_runtime)
        bus.listen("model_restart", lambda event: self.model_restarting())
        bus.listen("model_restarted", lambda event: self.model_restarted())

    def _on_runtime(self, event: dict) -> None:
        if event.get("state", {}).get("phase") == "ready":
            self.model_ready()

    # -- storage --------------------------------------------------------------

    def _load(self) -> None:
        if not self.root.is_dir():
            return
        for path in self.root.glob("*.json"):
            try:
                chat = Chat.model_validate_json(path.read_text())
            except (OSError, ValueError):
                continue  # a damaged file must not stop the app
            if "named" not in chat.model_fields_set:
                # Saved before chats knew who named them: a title that is not its request's
                # line is the user's (rename), and the model must not replace it.
                first = next((m.content for m in chat.messages if m.role == "user"), "")
                chat.named = "request" if not chat.title or chat.title == title_of(first) else "user"
            for message in chat.messages:  # interrupted by a crash or quit
                if message.status == "streaming":
                    message.status = "stopped"
                for call in message.tool_calls:
                    if call.command and call.command.status == "running":  # it ran, maybe in part
                        call.command = call.command.model_copy(update={"status": "interrupted"})
                        call.status, call.output = "rejected", INTERRUPTED_RUNNING
                    elif call.status in ("running", "awaiting"):
                        call.status, call.output = "rejected", "Interrupted before it ran."
            self._chats[chat.id] = chat

    def _restore(self) -> None:
        """Tasks that waited or ran when Meitapo closed go on once the model is ready: a
        waiting one keeps its turn, a running one continues where it stopped. Up to
        AUTO_RESUMES times each; after that it stays interrupted (the user may resume it), and
        the chat's requests after it wait too: one of them starting first would make it
        impossible to go on with."""
        held: set[str] = set()  # chats whose interrupted task waits for the user
        for task in self.tasks.interrupted:
            if task.chat_id in held:
                continue
            if task.auto_resumes < AUTO_RESUMES and self._resumable(task):
                self._requeue(task, "interrupted")
                if task.message_id:
                    task.auto_resumes += 1
            elif task.message_id:
                held.add(task.chat_id)
        self.tasks.save()

    def model_ready(self) -> None:
        """The model is ready (again): waiting tasks may start."""
        self._pump()

    def model_restarted(self) -> None:
        """The start after a sleep is over, whatever came of it (a failure is the runtime's
        to say): what waited on it goes on. Only this ends the wait: the runtime says
        "ready" for other changes too, while the old model may still hang."""
        self._restarting = False
        self._pump()

    def model_restarting(self) -> None:
        """The model is being started again because the computer slept (decision 70): a
        request to it may never end. The running task stops (a review with it) and goes
        on once the model is ready, after a note (its card tells the user why). One that
        waits for the user keeps waiting, and its answer goes on once the model is back.
        Nothing else starts meanwhile."""
        self._restarting = True
        task = self._running
        running = self._tasks.get(task.chat_id) if task is not None else None
        if task is None or task.stage == "waiting" or running is None or running.done():
            return
        self._slept.add(task.id)
        self._stopped_by[task.chat_id] = "slept"
        running.cancel()

    async def wait_cut(self) -> None:
        """Until the task a restart cut short has ended (a review it ran has closed its
        session); one that waits for the user may go on waiting."""
        while self._running is not None and self._running.stage != "waiting":
            await asyncio.sleep(RESTART_POLL)

    def _save(self, chat: Chat) -> None:
        if chat.id in self._deleted:
            return
        write_whole(self.root / f"{chat.id}.json", chat.model_dump_json())

    # -- queries --------------------------------------------------------------

    def list(self) -> list[dict]:
        return [c.summary() for c in sorted(self._chats.values(), key=lambda c: c.updated, reverse=True)]

    def get(self, chat_id: str) -> Chat:
        try:
            return self._chats[chat_id]
        except KeyError:
            raise ChatError(f"no chat {chat_id}", "chat.missing") from None

    def is_busy(self, chat_id: str) -> bool:
        """A request of this chat is running or waits its turn."""
        return any(t.active for t in self.tasks.of_chat(chat_id))

    # -- commands -------------------------------------------------------------

    def create(self, project: str = "", feature: str = "") -> Chat:
        return self._register(Chat(project=project, feature=feature))

    def _register(self, chat: Chat) -> Chat:
        self._chats[chat.id] = chat
        self._save(chat)
        self.bus.publish("chats", chats=self.list())
        return chat

    def rename(self, chat_id: str, title: str) -> Chat:
        """The user's own name for a task. The task of a feature is the feature: it is
        renamed with it."""
        chat = self.get(chat_id)
        text = " ".join(title.split())[: _projects.TITLE_LENGTH]
        if not text:
            raise ChatError("a task needs a title", "chat.title_empty")
        if chat.feature:
            try:
                self.update_feature(chat.feature, title=text)
            except ProjectError:
                pass  # the feature is gone; the chat keeps its own name
        if chat.title != text or chat.named != "user":
            chat.title, chat.named = text, "user"  # the model never renames it after this
            self._save(chat)
            self.bus.publish("chats", chats=self.list())
        return chat

    def delete(self, chat_id: str) -> None:
        self._deleted.add(chat_id)
        self.stop(chat_id)
        self.tasks.forget_chat(chat_id)
        self._publish_tasks()
        chat = self._chats.pop(chat_id, None)
        self._rules.pop(chat_id, None)
        self._starts.pop(chat_id, None)
        (self.root / f"{chat_id}.json").unlink(missing_ok=True)
        self.bus.publish("chats", chats=self.list())
        if chat is not None and chat.feature:
            # A feature is its chat: without it there is nothing left of the feature.
            try:
                self.projects.remove_feature(chat.feature)
            except ProjectError:
                pass
            self._publish_projects()

    def send(
        self, chat_id: str, text: str, *, thinking: bool = False, check: str = "", ran: bool = False,
        faults: Sequence[str] = (),
    ) -> Task:  # fmt: skip
        """Add the request as a task: it starts at once when nothing else runs, else it
        waits its turn (returns at once either way). Its message joins the chat when it
        starts, so a running task never sees a later request in its history."""
        text = text.strip()
        if not text:
            raise ChatError("empty message", "chat.empty")
        if self._base_url() is None:
            raise ChatError("the model is not ready yet", "model.not_ready")
        chat = self.get(chat_id)
        earlier = self.tasks.of_chat(chat_id)
        if not check and earlier and earlier[-1].check and earlier[-1].outcome == "asked":
            # The answer to a fix's question: what the fix goes on to change is checked the same way. Asked anew,
            # the model named another command (`uvicorn --reload`, no port), and the check ran that.
            check, ran, faults = earlier[-1].check, earlier[-1].ran, earlier[-1].faults
        task = self.tasks.add(chat_id, text, thinking, check, ran, faults)
        if not chat.title:
            chat.title = title_of(text)
            self._save(chat)
            self.bus.publish("chats", chats=self.list())
        self._publish_tasks()
        self._pump()
        return task

    async def wait(self, chat_id: str) -> None:
        """Until the chat has no task running or waiting (for unattended runs and tests)."""
        while self.is_busy(chat_id):
            running = self._tasks.get(chat_id)
            if self._running is not None and self._running.chat_id == chat_id and running is not None:
                await asyncio.gather(running, return_exceptions=True)
            else:
                await asyncio.sleep(0.02)

    def fix_preview(
        self, project_id: str, text: str, command: str, *, ran: bool, faults: Sequence[str] = (),
        thinking: bool = False,
    ) -> Chat:  # fmt: skip
        """A new task of a project that fixes what its preview shows wrong (decision 105): `command` is how the
        preview started it, so the app checks the fix with it and does not ask the model for one; `ran`: it did
        start, so the project's dependencies are not installed again; `faults`: the requests that answered
        wrongly ("GET /x"), which a check must have made to say they are fixed."""
        self.projects.get(project_id)  # ProjectError when it is gone
        if not text.strip():
            raise ChatError("empty message", "chat.empty")
        if self._base_url() is None:  # before a chat is made: none is left behind empty
            raise ChatError("the model is not ready yet", "model.not_ready")
        chat = self.create(project=project_id)
        self.send(chat.id, text, thinking=thinking, check=command, ran=ran, faults=faults)
        return chat

    def stop(self, chat_id: str) -> None:
        """Stop the chat's running task. Requests that wait their turn stay in the queue:
        the user stopped one task, not the ones sent after it (each has its own cancel)."""
        running = self._tasks.get(chat_id)
        if running and not running.done():
            self._forget_sleep(chat_id)
            running.cancel()

    def _forget_sleep(self, chat_id: str) -> None:
        """The user stops the task: it stays stopped, whatever stopped it before."""
        task = self._running
        if task is not None and task.chat_id == chat_id:
            self._slept.discard(task.id)
            self._stopped_by.pop(chat_id, None)

    def resume(self, task_id: str) -> Task:
        """A stopped or interrupted task goes on where it stopped: its chat keeps what it
        did, a note says it was stopped, and the model continues from there. Only the chat's
        last request can go on (a later one would be answered in between)."""
        task = self.tasks.get(task_id)
        if task is None:
            raise ChatError(f"no task {task_id}", "task.missing")
        if task.active:
            return task  # it waits or runs already
        if task.outcome not in ("stopped", "interrupted") or not self._resumable(task):
            raise ChatError("only the last request of a chat, stopped, can go on", "task.not_resumable")
        self._requeue(task, task.outcome)
        self.tasks.save()
        self._publish_tasks()
        self._pump()
        return task

    def _resumable(self, task: Task) -> bool:
        chat = self._chats.get(task.chat_id)
        if chat is None:
            return False
        if not task.message_id:
            return True  # it never started: it only takes its turn again
        last = next((m for m in reversed(chat.messages) if m.role == "user"), None)
        return last is not None and last.id == task.message_id

    def _requeue(self, task: Task, why: str) -> None:
        task.stage, task.outcome, task.finished, task.step, task.waiting_in = "queued", "", None, None, None
        task.checked = task.reviewed = False  # this run has checked and reviewed nothing yet
        task.first_at = None  # back in the order it was sent; "next" is the user's to ask again
        if task.message_id:
            task.resumes += 1
            self._resumed[task.id] = why

    def cancel(self, task_id: str) -> None:
        """Take a waiting task out of the queue, or stop it if it runs."""
        task = self.tasks.get(task_id)
        if task is None:
            raise ChatError(f"no task {task_id}", "task.missing")
        if task.stage == "queued":
            self._end(task, "stopped")
        elif task.active:
            running = self._tasks.get(task.chat_id)
            if running and not running.done():
                self._forget_sleep(task.chat_id)
                running.cancel()

    def run_next(self, task_id: str) -> Task:
        """Put a waiting task first: it starts when the running task ends. A request that an
        earlier request of its own chat is still waiting for cannot overtake it: the chat's
        messages would be answered out of order."""
        task = self.tasks.get(task_id)
        if task is None:
            raise ChatError(f"no task {task_id}", "task.missing")
        if task.stage != "queued":
            raise ChatError("only a waiting task can run next", "task.not_queued")
        if any(t.stage == "queued" and t.chat_id == task.chat_id and t.number < task.number for t in self.tasks.tasks):
            raise ChatError("an earlier request of this chat waits first", "task.chat_order")
        task.first_at = _now()
        self.tasks.save()
        self._publish_tasks()
        return task

    # -- the queue --------------------------------------------------------------

    def _pump(self) -> None:
        """Start the next waiting task when nothing runs and the model is ready."""
        if self._running is not None or self._restarting or self._base_url() is None:
            return
        for task in self.tasks.queued():
            chat = self._chats.get(task.chat_id)
            if chat is None:
                self._end(task, "interrupted")  # its chat was deleted
                continue
            answer = Message(role="assistant", status="streaming")
            resumed = bool(task.message_id)
            if resumed:
                # It ran before: it goes on where it stopped, after a note that says so.
                why = self._resumed.pop(task.id, "interrupted")
                note = Message(role="note", kind="resumed", detail={"why": why}, content=RESUMED[why])
                chat.messages += [note, answer]
                task.stage, task.started = "running", _now()  # the card counts this run's time
            else:
                question = Message(role="user", content=task.request)
                chat.messages += [question, answer]
                task.stage, task.started, task.message_id = "running", _now(), question.id
            self._running = task
            self.tasks.save()
            self._touch(chat)
            self.bus.publish("chats", chats=self.list())
            self._publish_tasks()
            self._tasks[chat.id] = asyncio.get_running_loop().create_task(self._run(task, chat, answer, resumed))
            return

    async def _run(self, task: Task, chat: Chat, answer: Message, resumed: bool = False) -> None:
        outcome = ""
        try:
            await self._turn(chat, answer, task.thinking, resumed=resumed)
        except asyncio.CancelledError:
            outcome = "stopped"
            raise
        except Exception:
            outcome = "error"
            raise
        finally:
            self._running = None
            self._stopped_by.pop(chat.id, None)
            ended = outcome or _outcome(chat, task)
            if task.id in self._slept and ended in ("stopped", "error"):
                # Cut short by the computer's sleep (stopped here, or its request failed
                # while the model started again): it goes on once the model is ready.
                self._requeue(task, "slept")
                self.tasks.save()
                self._publish_tasks()
            else:
                self._end(task, ended)
            self._slept.discard(task.id)
            try:
                if self._wants_name(chat, task) and (base_url := self._base_url()) is not None:
                    # Made now: a follow-up that starts next joins the chat at once.
                    payload = self._name_payload(chat)
                    naming = asyncio.get_running_loop().create_task(self._name(chat, base_url, payload))
                    self._naming.add(naming)
                    naming.add_done_callback(self._naming.discard)
            except Exception:  # a name is a nicety: the queue goes on without it
                log.exception("could not ask for a name for chat %s", chat.id)
            self._pump()  # the next task's request waits for the name's at the model server

    def _wants_name(self, chat: Chat, task: Task) -> bool:
        """The chat's first request is done (answered, asked, reported, rejected) and nobody named it:
        not the user, not a feature (its title is the user's)."""
        first = sum(m.role == "user" for m in chat.messages) == 1
        return (
            self._name_chats and first and chat.named == "request" and not chat.feature
            and task.outcome in ("answered", "asked", "reported", "rejected") and chat.id not in self._deleted
        )  # fmt: skip

    def _name_payload(self, chat: Chat) -> dict:
        """The request for a chat's name: the last step's request with NAME_ASK after it,
        so only the new tokens cost time."""
        payload = self._payload(chat, self._policy_for(chat.id), thinking=False, choice="none")
        request = next((m.content for m in chat.messages if m.role == "user"), "")
        quoted = " ".join(request.split())[:NAME_REQUEST_CHARS]
        payload["messages"].append({"role": "user", "content": NAME_ASK.format(request=quoted)})
        payload |= {"stream": False, "max_tokens": NAME_TOKENS}
        payload.pop("stream_options", None)
        return payload

    async def _name(self, chat: Chat, base_url: str, payload: dict) -> None:
        """The model names the chat (NAME_ASK). A reply that is not a name, or any failure,
        keeps the name from the request."""
        try:
            async with self._client_factory() as client:
                response = await client.post(f"{base_url}/v1/chat/completions", json=payload)
                response.raise_for_status()
                choice = response.json()["choices"][0]
                text = choice["message"].get("content") or ""
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            return
        if choice.get("finish_reason") == "length" or "<think" in text:
            return  # cut off, or still reasoning: not a whole name
        answer = next((m.content for m in reversed(chat.messages) if m.role == "assistant" and m.content.strip()), "")
        request = next((m.content for m in chat.messages if m.role == "user"), "")
        title = _titles.named(_clean(text), TITLE_LENGTH, answer, request)
        if title is None or chat.named != "request" or chat.id in self._deleted:
            return  # not a name, or the user named it meanwhile
        chat.title, chat.named = title, "model"
        self._save(chat)
        self.bus.publish("chats", chats=self.list())

    def _end(self, task: Task, outcome: str) -> None:
        self._resumed.pop(task.id, None)  # taken out of the queue before it went on
        task.outcome = outcome  # type: ignore[assignment]
        task.stage = "stopped" if outcome in ("stopped", "interrupted") else "done"
        task.finished, task.waiting_in, task.step = _now(), None, None
        self.tasks.save()
        self._publish_tasks()

    def _stage(self, chat: Chat, stage: str) -> str:
        """Move the chat's running task to a stage; returns the stage it was in."""
        task = self._running
        if task is None or task.chat_id != chat.id or task.stage == stage:
            return stage
        before, task.stage = task.stage, stage  # type: ignore[assignment]
        task.waiting_in = before if stage == "waiting" and before in ("running", "checking") else None
        task.checked = task.checked or stage == "checking"
        self.tasks.save()
        self._publish_tasks()
        return before

    def _doing(self, chat: Chat, call: ToolCall) -> None:
        """The running task's card says which call runs now."""
        task = self._running
        if task is not None and task.chat_id == chat.id:
            task.step, task.steps = Step.of(call.name, call.arguments), task.steps + 1
            self._publish_tasks()  # saved with the next stage change

    def _publish_tasks(self) -> None:
        self.tasks_revision += 1
        self.bus.publish("tasks", tasks=self.tasks.views(), revision=self.tasks_revision)

    # -- projects (app/projects.py) -------------------------------------------

    def project_views(self) -> builtins.list[dict]:
        out = []
        for project in self.projects.projects:
            folder = Path(project.path)
            rules = instructions.find(folder, self._policy()) if self._policy else None
            out.append(project.model_dump(mode="json") | {
                "folder": self._shown(folder), "exists": folder.is_dir(), "git": (folder / ".git").exists(),
                "instructions": rules.name if rules else "",  # the file the model is told, if any
            })  # fmt: skip
        return out

    def _publish_projects(self) -> None:
        self.bus.publish("projects", projects=self.project_views())

    def new_project(self, folder: str, name: str = "") -> _projects.Project:
        """A project for a folder the model may use (never secrets or Meitapo's own data;
        not the whole home folder or disk). The folder may not exist yet: a new project
        is built into it."""
        if not folder.strip():
            raise ProjectError("name the project's folder", "project.no_folder")
        try:
            real = self._policy().locate(folder) if self._policy else Path(folder).expanduser().resolve()
        except PathError as exc:
            raise ProjectError(str(exc), "project.unreachable", folder=folder) from None
        home = (self._policy().home if self._policy else Path.home()).resolve()
        if real in (home, Path(real.anchor)):
            raise ProjectError("a project is one folder, not the whole home folder or disk", "project.too_wide")
        if real.exists() and not real.is_dir():
            raise ProjectError(f"{folder} is a file, not a folder", "project.is_file", folder=folder)
        project = self.projects.add(name, real)
        self._publish_projects()
        return project

    def rename_project(self, project_id: str, name: str) -> None:
        self.projects.rename(project_id, name)
        self._publish_projects()

    def delete_project(self, project_id: str) -> None:
        """Forget the project, its features and its chats; its folder stays as it is."""
        self.projects.remove(project_id)
        for chat in [c for c in self._chats.values() if c.project == project_id]:
            self.delete(chat.id)
        self._publish_projects()

    def _project_policy(self, project_id: str) -> tuple[Path, Policy]:
        """The project's folder and the policy its files are read and written with."""
        project = self.projects.get(project_id)  # ProjectError when it is gone
        if self._policy is None:
            raise ProjectError("the project's folder is not reachable", "project.unreachable")
        return Path(project.path), self._policy()

    def project_folder(self, project_id: str) -> Path:
        folder, policy = self._project_policy(project_id)
        return project_files.root_of(folder, policy)

    def project_memory(self, project_id: str) -> project_files.Memory:
        folder, policy = self._project_policy(project_id)
        return project_files.read_memory(folder, policy)

    def save_project_memory(self, project_id: str, text: str) -> project_files.Memory:
        """The user's own edit of the project's memory: it is their approval, so no diff."""
        folder, policy = self._project_policy(project_id)
        return project_files.write_memory(folder, policy, text)

    def project_skills(self, project_id: str) -> builtins.list[skills.Skill]:
        folder, policy = self._project_policy(project_id)
        return project_files.list_skills(folder, policy)

    def preview_target(self, project_id: str) -> PreviewTarget:
        """The project's folder and the sandbox a start command of its preview would run in, the same one as
        the model's commands (the project's folder writable, secrets hidden). Called off the event loop: the
        first probe starts bubblewrap."""
        project = self.projects.get(project_id)
        folder, policy = self._project_policy(project_id)
        root = project_files.root_of(folder, policy)
        found = self._sandbox_result()
        return PreviewTarget(
            title=project.name,
            folder=root,
            shown=policy.show(root),
            confinement=sandbox.confine(found, policy, root),
            sandbox_code="" if found.note is None else found.note.code,
            worked=project.start,
        )

    async def guess_start(self, project_id: str, *, asked: bool = False) -> str:
        """The start command the model reads out of the project's files (agent/launch.py), or "" when it
        finds none. Only for a project that declares none; nothing is run here.

        The sheet asks by itself when it opens: then an answer about the same files is given again, and
        while a task runs the model is left to it (it has one slot: another question in it costs the task
        its prompt cache). `asked`: the user pressed for it, so the model is asked anew."""
        folder = self.project_folder(project_id)
        base_url = self._base_url()
        if base_url is None:
            raise ChatError("the model is not ready yet", "model.not_ready")
        limit = max(3000, min(12_000, supervisor.budget(self._context()) // 2))
        told = await asyncio.to_thread(launch.facts, folder, limit)
        kept = self._guesses.get(project_id)
        if not asked and kept is not None and kept[0] == told:
            return kept[1]
        flying = self._guessing.get(project_id)
        if flying is None or flying.done():
            if not asked and self._running is not None:
                raise ChatError("a task is running: the model is not asked on its own", "preview.guess_busy")
            flying = self._guessing[project_id] = asyncio.create_task(self._ask_start(project_id, base_url, told))
        return await asyncio.shield(flying)  # a sheet closed while the model answers: the answer is still kept

    async def _ask_start(self, project_id: str, base_url: str, told: str) -> str:
        async with self._client_factory() as client:
            try:
                command = await launch.guess(client, base_url, told)
            except (structured.StructuredError, httpx.HTTPError) as exc:
                raise ChatError(f"the model could not say how the project starts: {exc}", "preview.guess_failed", detail=exc) from exc
        self._guesses[project_id] = (told, command)
        return command

    def _on_previews(self, event: dict) -> None:
        """A command that served in a preview is remembered for its project; a remembered one that
        fails is forgotten. Each state of a preview counts once: the list keeps old previews."""
        for view in reversed(event.get("previews", [])):  # oldest first: the newest has the last word
            key = (view["id"], view["state"])
            if view["kind"] != "command" or view["state"] not in ("running", "failed") or key in self._previewed:
                continue
            self._previewed.add(key)
            if view["state"] == "running":
                self.projects.set_start(view["project_id"], view["command"])
            elif any(p.id == view["project_id"] and p.start == view["command"] for p in self.projects.projects):
                self.projects.set_start(view["project_id"], "")

    def new_feature(self, project_id: str, title: str, details: str = "") -> _projects.Feature:
        """A feature and its chat, named after it. Nothing runs until it is started."""
        chat = Chat(project=project_id)
        feature = self.projects.add_feature(project_id, title, details, chat.id)
        chat.feature, chat.title = feature.id, feature.title
        self._register(chat)
        self._publish_projects()
        return feature

    async def split_project(self, project_id: str, request: str) -> tuple[_projects.Feature, ...]:
        """A big request split into features (agent/split.py), each with its own chat and none
        started: the user starts them one by one, each with a fresh context. Refuses a request
        that is too long (it is not cut) and a split the model could not make."""
        self.projects.get(project_id)  # refuses an unknown project
        text = request.strip()
        if not text:
            raise _projects.ProjectError("the request to split is empty")
        if len(text) > feature_split.REQUEST_LENGTH:
            raise _projects.ProjectError(
                f"the request is longer than {feature_split.REQUEST_LENGTH} characters: split it in parts"
            )
        base_url = self._base_url()
        if base_url is None:
            raise _projects.ProjectError("the model is not running: start it, then split the request")
        async with self._client_factory() as client:
            try:
                drafts = await feature_split.derive(client, base_url, text)
            except (structured.StructuredError, httpx.HTTPError) as exc:
                raise _projects.ProjectError(f"the request could not be split: {exc}") from exc
        return tuple(self.new_feature(project_id, draft.title, draft.details) for draft in drafts)

    async def draft_issue(self, task_id: str) -> tuple[str, issue_draft.Draft]:
        """A GitHub issue drafted from a task of a project (agent/issue_draft.py), with the
        project's id. Nothing is created here: the user edits the draft and approves it
        (app/github.py). Refuses a task outside a project and a model that is not running."""
        task = self.tasks.get(task_id)
        if task is None:
            raise ChatError(f"no task {task_id}", "task.missing")
        project = self._project_of(self.get(task.chat_id))
        if project is None:
            raise ChatError("the task is not in a project: only a project's task becomes an issue", "github.no_project")
        return project[0].id, await self._draft_issue(project[0].id, task.request)

    async def draft_feature_issue(self, feature_id: str) -> tuple[str, issue_draft.Draft]:
        """A GitHub issue drafted from a feature: its title and description, as the feature starts."""
        project, feature = self.projects.find_feature(feature_id)  # ProjectError when it is gone
        request = f"{feature.title}\n\n{feature.details}" if feature.details else feature.title
        return project.id, await self._draft_issue(project.id, request)

    def pull_source_task(self, task_id: str) -> tuple[str, str, builtins.list[Path]]:
        """What a pull request is drafted from for a task of a project: the project's id, the request, and
        the files the task's chat changed (applied changes, not undone)."""
        task = self.tasks.get(task_id)
        if task is None:
            raise ChatError(f"no task {task_id}", "task.missing")
        chat = self.get(task.chat_id)
        project = self._project_of(chat)
        if project is None:
            raise ChatError("the task is not in a project: only a project's task becomes a pull request", "github.no_project")
        return project[0].id, task.request, self._changed_paths(chat)

    def pull_source_feature(self, feature_id: str) -> tuple[str, str, builtins.list[Path]]:
        """The same for a feature: its title and description, and the files its chat changed."""
        project, feature = self.projects.find_feature(feature_id)  # ProjectError when it is gone
        request = f"{feature.title}\n\n{feature.details}" if feature.details else feature.title
        chat = self._chats.get(feature.chat_id)
        return project.id, request, self._changed_paths(chat) if chat is not None else []

    def _changed_paths(self, chat: Chat) -> builtins.list[Path]:
        """The files the chat's changes wrote and still stand (not undone), in the order written."""
        found: builtins.list[Path] = []
        for message in chat.messages:
            for call in message.tool_calls:
                if call.change is None or call.change.status != "applied":
                    continue
                try:
                    path = Path(self.changes.get(call.change.id).path)
                except ChangeError:
                    continue  # the record is gone
                if path not in found:
                    found.append(path)
        return found

    def pull_diff_limit(self) -> int:
        """Characters of the diff the model may read to describe a change: what the review's prompt may
        take, halved, and never more than the app reads (the model's context size sets it)."""
        return min(pull_git.DIFF_LENGTH, supervisor.budget(self._context()) // 2)

    async def draft_pull(self, request: str, files: builtins.list[str], diff: str) -> issue_draft.Draft:
        """A pull request's title and description, written by the model from the work asked for, the
        files chosen and the diff. Nothing is created here (app/github.py)."""
        base_url = self._base_url()
        if base_url is None:
            raise ChatError("the model is not ready yet", "model.not_ready")
        async with self._client_factory() as client:
            try:
                return await issue_draft.derive_pull(
                    client, base_url, issue_draft.pull_request(request, files, diff), home=str(Path.home())
                )
            except (structured.StructuredError, httpx.HTTPError) as exc:
                raise ChatError(f"the pull request could not be drafted: {exc}", "github.draft_failed", detail=exc) from exc

    async def _draft_issue(self, project_id: str, request: str) -> issue_draft.Draft:
        base_url = self._base_url()
        if base_url is None:
            raise ChatError("the model is not ready yet", "model.not_ready")
        async with self._client_factory() as client:
            try:
                return await issue_draft.derive(client, base_url, request, home=str(Path.home()))
            except (structured.StructuredError, httpx.HTTPError) as exc:
                raise ChatError(f"the issue could not be drafted: {exc}", "github.draft_failed", detail=exc) from exc

    def update_feature(
        self, feature_id: str, title: str | None = None, details: str | None = None, done: bool | None = None
    ) -> None:
        feature = self.projects.update_feature(feature_id, title, details, done)
        chat = self._chats.get(feature.chat_id)
        if chat is not None and chat.title != feature.title:
            chat.title = feature.title
            self._save(chat)
            self.bus.publish("chats", chats=self.list())
        self._publish_projects()

    def delete_feature(self, feature_id: str) -> None:
        _, feature = self.projects.find_feature(feature_id)
        if feature.chat_id in self._chats:
            self.delete(feature.chat_id)  # takes the feature with it
        else:
            self.projects.remove_feature(feature_id)
            self._publish_projects()

    def start_feature(self, feature_id: str, *, thinking: bool = False) -> Task:
        """Send the feature's description as the first request of its chat."""
        _, feature = self.projects.find_feature(feature_id)
        request = f"{feature.title}\n\n{feature.details}" if feature.details else feature.title
        return self.send(feature.chat_id, request, thinking=thinking)

    def _project_of(self, chat: Chat) -> tuple[_projects.Project, _projects.Feature | None] | None:
        if not chat.project:
            return None
        try:
            project = self.projects.get(chat.project)
        except ProjectError:
            return None  # the project was removed
        return project, project.feature(chat.feature) if chat.feature else None

    def _shown(self, path: Path) -> str:
        return self._policy().show(path) if self._policy else str(path)

    def _scope(self, chat: Chat) -> str:
        """What the model is told about the chat's project (fixed for the chat)."""
        found = self._project_of(chat)
        if found is None:
            return ""
        project, feature = found
        return _projects.scope(project, feature, self._shown(Path(project.path)))

    def _read_rules(self, chat: Chat) -> str:
        """The user's and the chat's project's instructions, as the model is told them."""
        user = self._user_instructions().strip()[: instructions.USER_LENGTH]
        found = self._project_of(chat)
        policy = self._policy_for(chat.id)
        project = None
        memory = listing = ""
        if found is not None and policy is not None:
            folder = Path(found[0].path)
            limit = instructions.budget(self._context())
            room = max(limit - len(user), limit // 2)
            # Memory takes at most a third of the room and the skill list a sixth; the project's
            # own instructions keep at least half, so the three together never pass the room.
            memory = instructions.memory(folder, policy, room // 3)
            listing = skills.section(folder, policy, room // 6)
            project = instructions.read(folder, policy, max(room - len(memory) - len(listing), room // 2))
            if project is not None and project.kept == project.lines:  # the model is shown it whole
                self._seen.setdefault(chat.id, {})[project.path] = _digest(_read_text(project.path) or "")
        return "\n\n".join(part for part in (instructions.section(user, project), memory, listing) if part)

    def _placed(self, chat: Chat, request: str) -> str:
        """The request as the app reads it: in a project's chat, a request that names no
        path is about the project's folder, so the app opens it first, checks it after a
        change and builds into it, as if the user had named it."""
        found = self._project_of(chat)
        if found is None or any(self._names_a_place(chat, named) for named in guided.named_paths(request)):
            return request
        return f"{request}\n(In {self._shown(Path(found[0].path))}.)"

    def _names_a_place(self, chat: Chat, named: str) -> bool:
        """A path the user means: one in the home folder (~/...), or one that exists. Not
        an address in a specification (`/bookings`, `/api/v1`), which looks like a path."""
        if named.startswith("~"):
            return True
        policy = self._policy_for(chat.id)
        try:
            return policy is not None and policy.locate(named).exists()
        except (PathError, OSError):
            return False

    def decide(self, chat_id: str, call_id: str, decision: Decision) -> None:
        """The user's answer to a request: folder access, a file change, a command."""
        future = self._approvals.get(call_id)
        if future is None or future.done():
            raise ChatError("this is not waiting for a decision", "decision.not_waiting")
        future.set_result(decision)

    def edit_contract(self, chat_id: str, call_id: str, changes: bool, items: builtins.list[str]) -> None:
        """The user's version of the running task's contract (agent/contract.py): the review
        judges it, and the model is told before its next step."""
        chat = self.get(chat_id)
        running = self._running
        if running is None or running.chat_id != chat_id:
            raise ChatError("the task is not running", "contract.not_running")
        call = self._contract_call(chat, call_id)
        if call is None:
            raise ChatError("no contract of the running task", "contract.missing")
        terms = taskcontract.edited(changes, items)
        if terms is None:
            raise ChatError("a contract needs one to six conditions", "contract.invalid")
        call.detail = {**terms.detail(), "edited": "yes"}
        self._contracts[chat_id] = terms
        self._contract_edits[chat_id] = terms
        self._save(chat)
        message = next(m for m in chat.messages if call in m.tool_calls)
        self._publish_message(chat, message)

    @staticmethod
    def _contract_call(chat: Chat, call_id: str) -> ToolCall | None:
        """The current task's contract step with this id."""
        for message in reversed(chat.messages):
            if message.role == "user":
                return None
            for call in message.tool_calls:
                if call.id == call_id and call.name == taskcontract.TOOL and call.status == "done":
                    return call
        return None

    def undo(self, chat_id: str, change_id: str) -> None:
        chat = self.get(chat_id)
        try:
            change = self.changes.undo(change_id)
        except ChangeError as exc:
            raise ChatError(str(exc)) from exc
        for message in chat.messages:
            for call in message.tool_calls:
                if call.change and call.change.id == change_id:
                    call.change = call.change.model_copy(update={"status": change.status})
                    self._save(chat)
                    self._publish_message(chat, message)

    # -- the agent loop -----------------------------------------------------------

    async def _turn(self, chat: Chat, answer: Message, thinking: bool, *, resumed: bool = False) -> None:
        """One task, app-led. Each step the model must make one tool call (grammar-enforced):
        a tool, or a control action (answer, ask_user, build_project; see agent/tools.py).
        The app watches for no progress (the same call again, failures in a row, the step
        limit); then the model may only answer or ask the user. Before the final words, a
        project whose code changed is checked like a built one (install, static check,
        trial run, debug loop). So every request ends in a result, an honest report, or a
        precise question: never a silent stop.

        A resumed task (it was stopped, or Meitapo closed) goes straight to the model's steps:
        what it did before stays in the chat, and the files it changed are checked and
        reviewed at the end as if this run had changed them."""
        nudged = False  # reminded once about a repeated answer
        request = next((m.content for m in reversed(chat.messages) if m.role == "user"), "")
        request = self._placed(chat, request)
        self._starts.pop(chat.id, None)
        if not chat.project and (folder := self._named_folder(chat, request)) is not None:
            self._starts[chat.id] = folder  # relative paths start in the folder the request is about
        if not resumed:
            self._seen[chat.id] = {}  # a new task: what earlier tasks read is a line in the history now
            self._contracts.pop(chat.id, None)  # a new request: a new contract when its work starts
            self._contract_edits.pop(chat.id, None)
        # A resumed one keeps what it read before the stop in this session (each is checked
        # against the file as it is now); after Meitapo closed it reads again.
        self._seen.setdefault(chat.id, {})
        self._rules[chat.id] = self._read_rules(chat)
        self._mcp[chat.id] = {}  # filled in the `try`: a stop while servers start ends the task as stopped
        if not resumed:
            self._carry_plan(chat)  # carried when it first started
        done: dict[str, str] = {}  # calls made since the files last changed, and what they gave
        written: dict[str, str] = {}  # the keys in `done` of changes that were applied: their file
        failures = 0
        repeats = 0
        last_error = ""  # what the last failed call gave, for the note that ends the attempts
        stuck = ""  # why the model must finish now (a STUCK_REASONS code)
        changed: list[Path] = []  # files the task changed since the last check
        handoffs = 0  # unsolved checks handed back to the model
        acted = False  # the model made a tool call of its own in this task
        worked = False  # it changed a file or ran a command
        pushed: dict[str, int] = {}  # PUSHES used so far
        last_failed = False  # the model's last tool call failed
        repro: tuple[Path, str] | None = None  # a repair's folder and the command that shows the problem
        checks: dict[str, list[str]] = {}  # check lines the repair's failure points at (never to change)
        touched: dict[Path, str | None] = {}  # code files the task changed -> their content before it
        reviews = 0  # review rounds so far
        end_rounds = 0  # rounds of the user's task_end hooks so far
        plan_updates = 0  # update_plan calls in a row, with no other step between
        plan_armed = True  # a plan_open push may come: none yet, or work was done since the last
        plan_marked, plan_reports = 0, 0  # steps marked done; reports since one last was
        if resumed:
            prior_work = self._earlier_work(chat, changed, touched)
            acted, worked, repro, checks = prior_work.acted, prior_work.worked, prior_work.repro, prior_work.checks
            handoffs, reviews, end_rounds = prior_work.handoffs, prior_work.reviews, prior_work.end_rounds
        # A fix of a preview whose question the user answers: the model takes the answer (it may be "no"), and
        # what it changes is checked the preview's way. The app does not go on with the fix by itself.
        known = self._known_check(chat)
        answering = known is not None and self._answers_a_question(chat, known)
        if known and answering and repro is None and (folder := self._project_folder(chat)):
            repro = (folder, known.check)
        try:
            self._mcp[chat.id] = await self._mcp_tools()
            if resumed:
                pass  # the steps that open a task ran when it started
            elif self._policy is not None and self._wants_build(chat, request):
                try:
                    result = await self._guided(chat, answer, request)
                except guided.GuidedError:
                    # No usable plan: the general loop below takes the task.
                    answer.content, answer.tool_calls, answer.status = "", [], "streaming"
                else:
                    if not result.problem:
                        failure = await self._built(chat, result, changed, touched)
                        if failure:
                            end_rounds += 1  # the user's checks fail: the model fixes it
                            stuck = self._hooks_failed(chat, result.answer, failure, end_rounds)
                        else:  # reviewed like the model's own work; what blocks goes to the model
                            reviews, stuck, blocked = await self._review_round(chat, result.answer, touched, reviews)
                            if not blocked:
                                return
                    else:
                        handoffs += 1  # built, but broken: the model debugs it with the tools
                        self._handoff(chat, result)
                    answer = self._next_answer(chat)
            elif self._policy is not None:
                looked = await self._look(chat, answer, request)
                if looked:
                    answer = self._next_answer(chat)
                check = self._known_check(chat)  # a fix of a preview is a repair whatever was opened
                folder = self._project_folder(chat) if check else self._named_folder(chat, request) if looked else None
                if folder is not None and not answering and (check or guided.wants_repair(request)):
                    repair = await self._repair(chat, answer, request, folder, check)
                    if repair is None and check:
                        repro = (folder, check.check)  # what the model changes next is checked the preview's way
                        self._app_changes(chat, [], touched)  # the check passed with these: only reviewed
                        answer = self._next_answer(chat)  # the report is not dealt with: the model takes it
                    if repair is not None:
                        command, result = repair
                        repro, worked = (folder, command), True
                        if not result.problem:  # it passes now (or the user said no): the words
                            answer = self._next_answer(chat)
                            await self._stream(chat, answer, thinking, watch_repeats=False, choice="none")
                            if answer.status != "done":
                                return
                            # Then the end of the model's own work: the user's checks, the review.
                            self._app_changes(chat, changed, touched)
                            failure = await self._end_hooks(chat, answer, touched) if touched else ""
                            if failure:
                                end_rounds += 1
                                stuck = self._hooks_failed(chat, answer, failure, end_rounds)
                            else:
                                reviews, stuck, blocked = await self._review_round(
                                    chat, answer, touched, reviews, repair=command
                                )
                                if not blocked:
                                    return
                        else:
                            handoffs += 1  # the app could not fix it: the model debugs it with the tools
                            checks = await asyncio.to_thread(guided.failed_checks, result.output, folder)
                            # kept on the note, so a resumed task still guards the same check
                            self._handoff(chat, result, repro={
                                "repro": str(folder), "repro_command": command, "checks": json.dumps(checks),
                            })  # fmt: skip
                        answer = self._next_answer(chat)
            for step in range(MAX_STEPS):
                if step:
                    self._shorten_if_full(chat)
                    if (terms := self._contract_edits.pop(chat.id, None)) is not None:
                        chat.messages.append(Message(
                            role="note", kind="contract", content=CONTRACT_EDITED.format(contract=terms.text()),
                        ))  # fmt: skip
                    answer = Message(role="assistant", status="streaming")
                    chat.messages.append(answer)
                    self._touch(chat)
                final = bool(stuck) or step == MAX_STEPS - 1
                copies = pushed.get("copied", 0) < PUSH_LIMITS["copied"]
                await self._stream(
                    chat, answer, thinking, watch_repeats=not nudged, choice="auto" if self._policy else None,
                    copies=copies,
                )
                if answer.repeat and answer.detail.get("repeat") == "copied":
                    # Words that copy an earlier answer (see the final words below).
                    pushed["copied"] = 1
                    self._add_note(chat, answer, Message(
                        role="note", kind="push", detail={"reason": "copied"},
                        content=PUSH.format(reason=PUSHES["copied"]),
                    ))  # fmt: skip
                    continue
                if answer.repeat:
                    # Small models copy their own earlier answers (e.g. an old "I have no
                    # access" from before tools existed). Cut it, remind them, try once more.
                    nudged = True
                    chat.messages.append(Message(role="note", content=NUDGE))
                    continue
                if answer.status != "done":
                    return
                control = next((c for c in answer.tool_calls if c.name in CONTROL_TOOLS), None)
                push = ""
                if answer.kind == "cut" and answer.detail.get("reason") == "loop" and control is None and not answer.tool_calls:
                    push = "looped"  # words that went round are not an answer (Qwen3 1.7B, a step's words)
                elif answer.kind == "cut" and answer.detail.get("reason") == "narrated" and not answer.tool_calls:
                    push = "narrated"  # calls told in words, none made: nothing it tells happened
                elif control is not None and control.name == "ask_user" and not acted and guided.named_paths(request):
                    push = "look_first"  # it names something to look at, and nothing was looked at
                elif control is not None and control.name == "ask_user" and last_failed:
                    push = "after_failure"
                elif control is not None and control.name == "build_project" and not guided.names_place(request):
                    push = "ask_where"
                elif ((control is None and not answer.tool_calls) or (control is not None and control.name == "answer")) and (
                    not worked and guided.wants_repair(request)
                ):
                    push = "not_done"
                if push and pushed.get(push, 0) < PUSH_LIMITS[push] and not final:
                    pushed[push] = pushed.get(push, 0) + 1
                    answer.tool_calls = []  # the call is not made; the note says why
                    self._add_note(chat, answer, Message(
                        role="note", kind="push", detail={"reason": push}, content=PUSH.format(reason=PUSHES[push]),
                    ))  # fmt: skip
                    continue
                if control is not None and control.name == "ask_user":
                    return self._question(chat, answer, control)
                if control is not None and control.name == "build_project":
                    answer.tool_calls = []
                    try:
                        result = await self._guided(chat, answer, _build_request(request, control))
                    except guided.GuidedError as exc:
                        # The facts, or the model describes a build that never happened.
                        stuck = "build_failed"
                        self._stuck(chat, stuck, failure=_build_failure(exc, answer))
                        continue
                    if not result.problem:
                        failure = await self._built(chat, result, changed, touched)
                        if failure:
                            end_rounds += 1
                            stuck = self._hooks_failed(chat, result.answer, failure, end_rounds) or stuck
                            continue
                        if final:
                            return
                        reviews, blocked_by, blocked = await self._review_round(chat, result.answer, touched, reviews)
                        if not blocked:
                            return
                        stuck = blocked_by or stuck
                        continue
                    handoffs += 1
                    self._handoff(chat, result)
                    continue
                if control is not None or not answer.tool_calls or final:
                    # Done, or out of moves: check what changed, then the words.
                    if control is not None and control.name == "answer" and not answer.content.strip():
                        answered = _json_call({"name": "answer", "arguments": control.arguments})
                        answer.content = _spoken(answered[1] if answered else {})
                    answer.tool_calls = []  # an `answer` call (or a forced end) becomes words
                    # First whether the words end the work at all. While its own plan has open
                    # steps they are a report on the way, not the end (Gemma 4 12B wrote one
                    # after nearly every file of DeskFlow): the task goes on with the next
                    # step, as often as work was done since the last report. Only words that
                    # may ask the user something are read (a question waits for the user).
                    checklist = taskplan.latest(self._current(chat)) or []
                    marked = len(checklist) - len(taskplan.open_steps(checklist))
                    if marked > plan_marked:  # the plan moved: reports count from here
                        plan_marked, plan_reports = marked, 0
                    on_the_way = (
                        bool(taskplan.open_steps(checklist)) and not final and plan_armed and plan_reports < PLAN_REPORTS
                    )
                    if final or (on_the_way and not guided.may_ask(answer.content)):
                        reply = None
                    else:
                        reply = await self._reply_of(chat, answer, request)
                    waits = reply is not None and reply.waits
                    if on_the_way and not waits:
                        plan_armed, plan_reports = False, plan_reports + 1
                        steps = taskplan.render(checklist, open_only=True)
                        self._add_note(chat, answer, Message(
                            role="note", kind="push", detail={"reason": "plan_open"},
                            content=PUSH.format(reason=PUSHES["plan_open"].format(steps=steps)),
                        ))  # fmt: skip
                        continue
                    # "Continuing." with no call has stopped: sent back before anything is checked.
                    if reply is not None and reply.goes_on:
                        answer.detail = {**answer.detail, "announced": "1"}  # said work, did none (see _compact)
                    checked, verified = False, None
                    if reply is not None and reply.goes_on and repro and changed:
                        # A repair: the failing check, run on the changed code, says whether it
                        # is done, not the words. Qwen3 1.7B fixed py-average (PASS), wrote "the
                        # next step is to confirm the fix", was sent back to make a step, and
                        # rewrote the program and its check. Passed: it goes on to the review.
                        verified, changed, checked = await self._verify(chat, answer, request, changed, repro), [], True
                    fixed = checked and verified is not None and not verified.problem
                    goes_on = reply is not None and reply.goes_on and not fixed
                    if goes_on and pushed.get("goes_on", 0) < PUSH_LIMITS["goes_on"]:
                        pushed["goes_on"] = pushed.get("goes_on", 0) + 1
                        self._add_note(chat, answer, Message(
                            role="note", kind="push", detail={"reason": "goes_on"},
                            content=PUSH.format(reason=PUSHES["goes_on"]),
                        ))  # fmt: skip
                        continue
                    read = answer
                    if not checked:
                        verified = await self._verify(chat, answer, request, changed, repro)
                    changed = []  # checked: only later changes need another check
                    if verified is not None and self._missed(chat, verified) and not final:
                        continue
                    if verified is not None and verified.problem:
                        if not final and handoffs < MAX_HANDOFFS:
                            # The check failed: not done yet. The model debugs it with the tools.
                            handoffs += 1
                            self._handoff(chat, verified)
                            continue
                        self._stuck(chat, "check_failed", verified.answer)  # the words must say so
                    if verified is not None:
                        answer = self._next_answer(chat)
                    if verified is not None or not answer.content.strip():
                        copies = pushed.get("copied", 0) < PUSH_LIMITS["copied"]
                        await self._stream(chat, answer, thinking, watch_repeats=False, choice="none", copies=copies)
                        if answer.repeat:
                            # It copied an earlier answer (a small model with nothing to say
                            # repeats itself). Cut, said so, once more in its own words.
                            pushed["copied"] = 1
                            self._add_note(chat, answer, Message(
                                role="note", kind="push", detail={"reason": "copied"},
                                content=PUSH.format(reason=PUSHES["copied"]),
                            ))  # fmt: skip
                            answer = self._next_answer(chat)
                            await self._stream(chat, answer, thinking, watch_repeats=False, choice="none")
                    said_nothing = answer.status == "done" and not answer.content.strip() and not answer.tool_calls
                    if said_nothing and pushed.get("words_only", 0) < PUSH_LIMITS["words_only"]:
                        # No words to show: only a tool call written as text (cut by
                        # `_clean`), or a call in the model's own format that the server
                        # dropped (gpt-oss calls `answer` again). Once more, in words
                        # (a blank is worse than one more short answer).
                        pushed["words_only"] = 1
                        self._add_note(chat, answer, Message(
                            role="note", kind="push", detail={"reason": "words_only"},
                            content=PUSH.format(reason=PUSHES["words_only"]),
                        ))  # fmt: skip
                        answer = self._next_answer(chat)
                        await self._stream(chat, answer, thinking, watch_repeats=False, choice="none")
                    if answer.status == "done" and not answer.content.strip() and not answer.tool_calls:
                        answer.kind = "no_answer"  # said nothing: the UI says so, never a blank
                        self._save(chat)
                        self._publish_message(chat, answer)
                    if answer is not read:  # new last words after the check: read those
                        reply = await self._reply_of(chat, answer, request)
                    waits = reply is not None and reply.waits
                    if touched and not final and not waits:
                        # The user's checks for the end of a task, before the supervisor: a
                        # failure goes back to the model, a bounded number of times.
                        failure = await self._end_hooks(chat, answer, touched)
                        if failure:
                            end_rounds += 1
                            stuck = self._hooks_failed(chat, answer, failure, end_rounds) or stuck
                            continue
                    if not final and not waits:
                        # The supervisor: a fresh look at the work. What blocks goes back to
                        # the model; the next round is a new review of the result.
                        reviews, blocked_by, blocked = await self._review_round(
                            chat, answer, touched, reviews, repair=repro[1] if repro else ""
                        )
                        if blocked:
                            stuck = blocked_by or stuck
                            continue
                    self._mark_question(chat, answer, reply)
                    return
                cut_off, cut_note = False, CUT_CALL
                # A copy: the app may add a step of its own among them (the task contract).
                for call in list(answer.tool_calls):
                    if answer.kind == "cut" and answer.detail.get("reason") == "loop" and not _parses(call.arguments):
                        self._finish(chat, answer, call, "error", LOOP_CALL)
                        failures, last_failed, last_error = failures + 1, True, LOOP_CALL
                        continue
                    if answer.kind == "cut" and answer.detail.get("reason") == "length" and not _parses(call.arguments):
                        # Its arguments end where the context ended: running it would only
                        # say "unterminated string", and the model would not know why.
                        if not cut_off:  # the room the next reply needs
                            cut_note = CUT_CALL + (CUT_ROOM if self._shorten_if_full(chat, force=True) else "")
                        self._finish(chat, answer, call, "error", cut_note)
                        failures, last_failed, last_error, cut_off = failures + 1, True, cut_note, True
                        continue
                    key = f"{call.name}:{_normalized(call.arguments)}"
                    if key in done:
                        before = done[key]
                        said = (
                            REPEATED_WRITE.format(path=written[key], earlier=before)
                            if key in written
                            else REPEATED.format(earlier=before)
                        )
                        self._finish(chat, answer, call, "error", said)
                        repeats += 1
                        if repeats >= MAX_REPEATS:
                            stuck = stuck or "repeat"
                        continue
                    if call.name == taskplan.TOOL:
                        # The checklist: kept by the app, not a step of the work itself.
                        self._update_plan(chat, answer, call, idle=plan_updates >= PLAN_UPDATES)
                        plan_updates += 1
                        done[key] = _clip(call.output, EARLIER_CHARS)
                        if call.status == "error":
                            failures, last_failed, last_error = failures + 1, True, call.output
                        continue
                    plan_updates = 0
                    acted = True
                    line = self._breaks_check(chat, call, repro, checks)
                    if line is not None:
                        self._finish(chat, answer, call, "error", CHECK_EDIT.format(line=line))
                        failures, last_failed, last_error = failures + 1, True, CHECK_EDIT.format(line=line)
                        continue
                    if call.name in WRITES:
                        terms = await self._contract(chat, answer, request, before=call)
                        if terms is not None and not terms.changes and workflows.mode(request) in ("answer", "analyze", "review"):
                            said = NO_CHANGE_ASKED.format(path=self._shown_path(chat, call))
                            self._finish(chat, answer, call, "error", said)
                            failures, last_failed, last_error = failures + 1, True, said
                            continue
                    unread = self._unread(chat, call)
                    if unread is not None:
                        self._finish(chat, answer, call, "error", unread)
                        failures, last_failed, last_error = failures + 1, True, unread
                        continue
                    await self._run_one(chat, answer, call)
                    self._mark_seen(chat, call)
                    done[key] = _clip(call.output, EARLIER_CHARS)
                    # An MCP tool acts outside the files (an issue, a page, a database), so
                    # it counts as work, and after it the same call may give something new.
                    # A change of comments only is no work: the code runs as before.
                    coded = call.change is not None and call.change.status == "applied" and not self._cosmetic(call)
                    did = (
                        (call.command is not None and call.command.status == "done")
                        or coded
                        or (call.mcp is not None and call.mcp.status == "done")
                    )
                    worked = worked or did
                    failures = failures + 1 if call.status == "error" else 0
                    last_failed = call.status == "error"
                    if not last_failed:
                        pushed.pop("goes_on", None)  # it did something: the next stop may be pushed again
                        pushed.pop("narrated", None)
                    if did and not last_failed:
                        plan_armed = True  # work since the last plan_open push (a failed run is none)
                    if last_failed:
                        last_error = done[key]
                    if call.mcp is not None and call.mcp.status == "done":
                        done = {key: done[key]}  # only this very call again is a repeat
                    if call.change is not None and call.change.status == "applied":
                        written = {key: call.change.path}
                        # The code changed: running the same check or reading the same file
                        # again is progress now, not a repeat.
                        if coded:
                            done = {key: done[key]}
                        else:  # comments only: what reads give changed, what commands do did not
                            done = {k: v for k, v in done.items() if k.startswith(_RUNS) or k == key}
                        if Path(call.change.path).name in instructions.FILES and chat.project:
                            self._publish_projects()  # the project view shows the file it has now
                        self._record_change(chat, call, changed, touched)
                if failures >= MAX_FAILURES:
                    stuck = stuck or "failures"
                if stuck or step == MAX_STEPS - 2:
                    stuck = stuck or "step_limit"
                    self._stuck(chat, stuck, failure=last_error if last_failed else "")
        except asyncio.CancelledError:
            # Stopped while it wrote, or while a tool ran after it wrote (a command): the
            # task ends as stopped, never as answered. _stream / _run_one recorded the rest.
            if answer.status in ("streaming", "done"):
                answer.status = "stopped"
        except Exception as exc:
            # A defect of the app, not of the model: the task never stops in silence.
            log.exception("the task in chat %s failed", chat.id)
            error = f"{type(exc).__name__}: {exc}"[:300]
            self._add_note(chat, answer, Message(role="note", kind="app_error", detail={"error": error}))
            raise
        finally:
            self._auto_approve.discard(chat.id)  # "allow everything" lasts one task
            chat.updated = _now()
            self._save(chat)
            self.bus.publish("chats", chats=self.list())

    def _record_change(
        self, chat: Chat, call: ToolCall, changed: builtins.list[Path], touched: dict[Path, str | None]
    ) -> None:
        """An applied change: the file to check, and its text before the task (to review)."""
        assert call.change is not None
        # The file really written: an edit whose text was in another file changed that one
        # (Toolbox.owner_of), not the path the call named.
        record: Change | None
        try:
            record = self.changes.get(call.change.id)
            written: Path | None = Path(record.path)
        except ChangeError:  # the record is gone: the path as shown on the call
            record, written = None, self._located(chat, call.change.path)
        if written is not None:
            changed.append(written)
            if written.suffix in facts.CODE_SUFFIXES and written not in touched:
                # Without the text before, the file is reviewed whole, as a new one.
                touched[written] = record.before if record is not None else None

    def _earlier_work(self, chat: Chat, changed: builtins.list[Path], touched: dict[Path, str | None]) -> _Earlier:
        """What a resumed task did before it stopped, from its messages: the files it changed
        (still to check and review), the repair it is in, its handoffs and review rounds."""
        earlier = _Earlier()
        for message in self._current(chat):
            if message.kind == "handoff":
                earlier.handoffs += 1
                d = message.detail
                if "repro" in d and earlier.repro is None:
                    earlier.repro = (Path(d["repro"]), d.get("repro_command", ""))
                    try:
                        earlier.checks = json.loads(d.get("checks") or "{}")
                    except ValueError:
                        earlier.checks = {}
            elif message.kind == "supervisor" and message.detail.get("round"):
                earlier.reviews += 1
            elif message.kind == "hook":
                earlier.end_rounds += 1
            for call in message.tool_calls:
                if call.name in CONTROL_TOOLS or call.name in (taskplan.TOOL, userhooks.TOOL):
                    continue
                earlier.acted = earlier.acted or not call.app  # the model's own call
                earlier.worked = earlier.worked or (
                    (call.command is not None and call.command.status == "done")
                    or (call.change is not None and call.change.status == "applied")
                    or (call.mcp is not None and call.mcp.status == "done")
                )
                if call.change is not None and call.change.status == "applied":
                    self._record_change(chat, call, changed, touched)
        return earlier

    @staticmethod
    def _current(chat: Chat) -> builtins.list[Message]:
        """The running task's messages: from the user's last request on."""
        start = max((i for i, m in enumerate(chat.messages) if m.role == "user"), default=0)
        return chat.messages[start:]

    def _carry_plan(self, chat: Chat) -> None:
        """A new request in a chat whose earlier plan has steps not done: the plan goes in
        as a note (see PLAN_CARRIED), before the answer being made. Kept in the chat, so the
        history stays the same at every step."""
        start = max((i for i, m in enumerate(chat.messages) if m.role == "user"), default=0)
        earlier = taskplan.latest(chat.messages[:start])
        if not earlier or not taskplan.open_steps(earlier):
            return
        note = Message(
            role="note", kind="plan", detail={"plan": taskplan.view(earlier)},
            content=PLAN_CARRIED.format(plan=taskplan.render(earlier)),
        )  # fmt: skip
        at = len(chat.messages) - (1 if chat.messages and chat.messages[-1].status == "streaming" else 0)
        chat.messages.insert(at, note)
        self._touch(chat)

    def _update_plan(self, chat: Chat, answer: Message, call: ToolCall, idle: bool) -> None:
        """An update_plan call: the plan as kept, or why it was not."""
        self._doing(chat, call)
        if idle:
            left = taskplan.open_steps(taskplan.latest(self._current(chat)) or [])
            then = PLAN_NEXT.format(step=left[0].step) if left else PLAN_ALL_DONE
            return self._finish(chat, answer, call, "error", PLAN_IDLE.format(next=then))
        try:
            steps, changed = taskplan.parse(call.arguments)
        except taskplan.PlanError as exc:
            return self._finish(chat, answer, call, "error", f"Error: {exc}.")
        call.detail = {"plan": taskplan.view(steps)}  # as kept: statuses read, one in progress
        self._finish(chat, answer, call, "done", taskplan.result(steps, changed))
        task = self._running
        if task is not None and task.chat_id == chat.id:
            task.plan_done, task.plan_total = sum(s.status == "done" for s in steps), len(steps)
            self.tasks.save()
            self._publish_tasks()

    def _shorten_if_full(self, chat: Chat, force: bool = False) -> bool:
        """Put a checkpoint into a chat whose last step filled most of the model's context:
        what is before it is sent short from now on (see `history`). `force`: the model's
        server refused the prompt as too long. True when a checkpoint went in."""
        messages = chat.messages
        end = len(messages) - (1 if messages and messages[-1].status == "streaming" else 0)  # not the answer being made
        context = self._context()
        measured = [m.stats for m in messages[:end] if m.role == "assistant" and m.stats is not None]
        if not force:
            if not context or not measured or measured[-1].context_used < SHORTEN_AT * context:
                return False
        starts = [i for i in range(end) if messages[i].role == "user"]
        if not starts:
            return False
        start = starts[-1]
        prior = max((i for i in range(end) if messages[i].kind == "checkpoint"), default=-1)
        now = measured[-1].context_used if measured else 0
        if not force and prior >= 0 and start <= prior + 1 and now < SHORTEN_ALWAYS * context:
            # A checkpoint of this task already (in it, or put right before its request): one
            # more only once enough was added since, measured after that one; an earlier
            # task's sizes say nothing of this one.
            since = next((m.stats for m in messages[prior:end] if m.role == "assistant" and m.stats is not None), None)
            if since is not None and now - since.context_used < SHORTEN_GAIN * context:
                return False  # little added since the last one: shortening again gains nothing
        at = end - KEEP_WHOLE
        if at <= max(prior, start) + 1:
            # The task's own steps are too few to shorten: shorten the earlier tasks, if
            # some are not behind a checkpoint yet.
            if not any(prior < i for i in starts[:-1]):
                return False
            at = start
        messages.insert(at, Message(role="note", kind="checkpoint"))
        self._seen.pop(chat.id, None)  # what was read is a line now: read again before a rewrite
        self._touch(chat)
        return True

    def _breaks_check(
        self, chat: Chat, call: ToolCall, repro: tuple[Path, str] | None, checks: dict[str, builtins.list[str]]
    ) -> str | None:
        """The failed check line a write or edit of the model's would change, or None."""
        policy = self._policy_for(chat.id)
        if not checks or repro is None or policy is None or call.name not in ("write_file", "edit_file"):
            return None
        try:
            located = policy.locate(_call_path(call))
        except PathError:
            return None
        content = _edited_content(located, call)
        if content is None and call.name == "edit_file":
            # The edit tool makes it in the one file that has the text (see Toolbox.owner_of).
            old, new = _edit_texts(call)
            owner = Toolbox(policy, self.changes, chat.id).owner_of(located, old)
            current = _read_text(owner) if owner is not None else None
            if owner is None or current is None:
                return None
            located, content = owner, current.replace(old, new, 1)
        return None if content is None else _changed_check(located, repro[0], content, checks)

    def _wants_build(self, chat: Chat, request: str) -> bool:
        """A request to create a new project. The words say so, and the disk does not say
        otherwise: a request that names an existing folder or file of code is about that
        code, whatever verbs it uses ("make test fails in ~/x" is not "make me a project")."""
        policy = self._policy_for(chat.id)
        if policy is None or not guided.wants_new_files(request):
            return False
        for named in guided.named_paths(request):
            try:
                path = policy.locate(named)
            except PathError:
                continue
            if path.is_file() or (path.is_dir() and path != policy.home and facts.code_files(path)):
                return False
        return True

    async def _look(self, chat: Chat, answer: Message, request: str) -> bool:
        """Open the folders and files the request names, as the app's own calls, so the
        model starts from what is there instead of guessing (or asking). Reads outside
        trusted folders still ask the user. True if anything was opened."""
        policy = self._policy_for(chat.id)
        if policy is None:
            return False
        opened = 0
        for named in guided.named_paths(request):
            try:
                path = policy.locate(named)
            except PathError:
                continue
            if path == policy.home or not (path.is_dir() or path.is_file()):
                continue
            if path == policy.base and self._outline(chat, answer, policy):
                opened += 1  # the project's own folder: its map, not its top level
                if opened == MAX_LOOKS:
                    break
                continue
            call = await self._tool(chat, answer, "list_dir" if path.is_dir() else "read_file", path=named)
            if call.status == "rejected":
                break
            self._mark_seen(chat, call)
            opened += 1
            if opened == MAX_LOOKS:
                break
        if not opened:
            return False
        answer.status = "done"
        self._save(chat)
        self._publish_message(chat, answer)
        return True

    def _outline(self, chat: Chat, answer: Message, policy: Policy) -> bool:
        """A project's map at the start of a task in its chat: its code files and what each
        defines, as the app's own step. The model starts from what is written, not from a
        folder's top level (`app/`, `templates/`) and its own guess. True if shown."""
        root = policy.base
        if root is None or not root.is_dir() or policy.check_read(root) is not None:
            return False
        text = facts.outline(root)
        if not text:
            return False
        call = ToolCall(id=_id(), name="project_outline", arguments=json.dumps({"path": policy.show(root)}, ensure_ascii=False), app=True)
        answer.tool_calls.append(call)
        self._finish(chat, answer, call, "done", _clip(text, OUTLINE_CHARS))
        return True

    async def _contract(
        self, chat: Chat, answer: Message, request: str, before: ToolCall | None = None, show: bool = True
    ) -> taskcontract.Contract | None:
        """The task's contract, made once when its work starts (agent/contract.py) and shown
        as a step of the app's, before `before` (the call that starts the work). Made for the
        review when nothing made it earlier (`show` False: the review shows it, item by
        item). None when the model gave no usable one: the work goes on as before."""
        if chat.id in self._contracts:
            return self._contracts[chat.id]
        earlier = self._contract_shown(chat)
        if earlier is not None:  # a resumed task made it before the stop
            self._contracts[chat.id] = earlier
            return earlier
        base_url = self._base_url()
        if base_url is None:
            return None
        async with self._client_factory() as client:
            try:
                terms: taskcontract.Contract | None = await taskcontract.derive(client, base_url, request)
            except (structured.StructuredError, httpx.HTTPError):
                terms = None
        self._contracts[chat.id] = terms
        if terms is not None and show:
            call = ToolCall(id=_id(), name=taskcontract.TOOL, arguments="{}", app=True, detail=terms.detail())
            at = answer.tool_calls.index(before) if before in answer.tool_calls else len(answer.tool_calls)
            answer.tool_calls.insert(at, call)
            self._finish(chat, answer, call, "done", terms.text())
        return terms

    @staticmethod
    def _contract_shown(chat: Chat) -> taskcontract.Contract | None:
        """The contract the current task showed (since its request), if any."""
        for message in reversed(chat.messages):
            if message.role == "user":
                return None
            for call in message.tool_calls:
                if call.name == taskcontract.TOOL and call.status == "done":
                    return taskcontract.Contract.from_detail(call.detail)
        return None

    def _shown_path(self, chat: Chat, call: ToolCall) -> str:
        """The path a call names, as the user sees it."""
        try:
            named = str(json.loads(call.arguments or "{}").get("path") or "")
        except (ValueError, AttributeError):
            return "the file"
        located = self._located(chat, named)
        policy = self._policy_for(chat.id)
        return policy.show(located) if located is not None and policy is not None else (named or "the file")

    def _unread(self, chat: Chat, call: ToolCall) -> str | None:
        """Why a write of the model's may not overwrite a file (see UNREAD), or None."""
        policy = self._policy_for(chat.id)
        if call.name != "write_file" or policy is None:
            return None
        try:
            path = policy.locate(str(json.loads(call.arguments or "{}").get("path") or ""))
        except (PathError, ValueError, AttributeError):
            return None  # the tool says what is wrong with it
        text = _read_text(path) if path.is_file() else None
        if not text or not text.strip() or self._seen.get(chat.id, {}).get(path) == _digest(text):
            return None
        names = facts.top_level_names(text)
        shown = ", ".join(names[:20]) + (", …" if len(names) > 20 else "") if names else "no top-level names"
        return UNREAD.format(path=policy.show(path), lines=len(text.splitlines()), names=shown)

    def _located(self, chat: Chat, path: str) -> Path | None:
        policy = self._policy_for(chat.id)
        try:
            return policy.locate(path) if policy is not None else None
        except PathError:
            return None

    def _cosmetic(self, call: ToolCall) -> bool:
        """Whether an applied change touched only comments and blank space."""
        try:
            change = self.changes.get(call.change.id) if call.change is not None else None
        except ChangeError:
            return False
        return (
            change is not None and change.before is not None
            and codecheck.same_code(Path(change.path), change.before, change.after)
        )  # fmt: skip

    def _mark_seen(self, chat: Chat, call: ToolCall) -> None:
        """The file a finished read or write left in front of the model, as it is now."""
        written = call.change is not None and call.change.status == "applied"
        if call.status != "done" or not (call.name == "read_file" or written):
            return
        policy = self._policy_for(chat.id)
        if written and call.change is not None:
            try:
                path: Path | None = Path(self.changes.get(call.change.id).path)  # wherever the call pointed
            except ChangeError:
                return
        else:
            try:
                path = policy.locate(str(json.loads(call.arguments or "{}").get("path") or "")) if policy else None
            except (PathError, ValueError, AttributeError):
                return
        text = _read_text(path) if path is not None and path.is_file() else None
        if path is not None and text is not None:
            self._seen.setdefault(chat.id, {})[path] = _digest(text)

    def _named_folder(self, chat: Chat, request: str) -> Path | None:
        """The first existing folder the request names (a named file's folder), not home."""
        policy = self._policy_for(chat.id)
        if policy is None:
            return None
        for named in guided.named_paths(request):
            try:
                path = policy.locate(named)
            except PathError:
                continue
            folder = path if path.is_dir() else path.parent if path.is_file() else None
            if folder is not None and folder != policy.home and folder.is_relative_to(policy.home):
                return folder
        return None

    def _known_check(self, chat: Chat) -> Task | None:
        """The running task, when the app knows the command that shows its problem (a fix of a preview)."""
        task = self._running
        return task if task is not None and task.chat_id == chat.id and task.check else None

    def _answers_a_question(self, chat: Chat, check: Task) -> bool:
        """The running fix of a preview is the user's reply in it (send() carried the check), not its start."""
        return sum(task.check == check.check for task in self.tasks.of_chat(chat.id)) > 1

    def _project_folder(self, chat: Chat) -> Path | None:
        project, policy = self._project_of(chat), self._policy_for(chat.id)
        if project is None or policy is None:
            return None
        try:
            return project_files.root_of(Path(project[0].path), policy)
        except PathError:
            return None

    async def _repair(
        self, chat: Chat, answer: Message, request: str, folder: Path, check: Task | None = None
    ) -> tuple[str, CheckResult] | None:
        """A repair in a named folder, led by the app as a build is: the model names the
        command that shows the problem (one narrow question), the app runs it in a trial
        copy and debugs it (exact fixes, a diagnosis, one action, run again). Returns the
        command and how it ended; None when no command could be found (the free loop
        takes the task).

        `check` (a fix of a preview): its command is known and starts a server, so the model is not
        asked for one. None too when that check finds nothing wrong, or passes without having made a
        request the report is about: the free loop takes the report."""
        policy = self._policy_for(chat.id)
        base_url = self._base_url()
        if policy is None or base_url is None:
            return None
        shown = policy.show(folder)
        command, ran = (check.check, check.ran) if check else ("", False)
        async with self._client_factory() as client:
            if not command:
                try:
                    command = await guided.repro_command(client, base_url, request, shown, _listing(folder))
                except (guided.GuidedError, httpx.HTTPError):
                    return None
            if not command:
                return None
            plan = guided.Plan(folder=shown, files=[], start=command, kind="server" if check else "program")
            result = await self._guided_check(chat, answer, client, base_url, request, plan, {}, ran=ran)
        if check and not any(c.status == "error" for m in chat.messages for c in m.tool_calls):
            return None
        if self._missed(chat, result):
            return None
        return command, result

    def _missed(self, chat: Chat, result: CheckResult) -> bool:
        """A fix of a preview passed without making a request its report is about: the model is told, once."""
        check = self._known_check(chat)
        if check is None or result.problem or result.reached is None:
            return False
        missed = ", ".join(wanted for wanted in check.faults if wanted not in result.reached)
        if not missed or any(m.kind == "unreached" for m in self._current(chat)):
            return False
        note = Message(role="note", kind="unreached", detail={"requests": missed}, content=UNREACHED.format(requests=missed))
        self._add_note(chat, result.answer, note)
        return True

    def _stuck(self, chat: Chat, reason: str, after: Message | None = None, failure: str = "") -> None:
        """Tell the model to stop trying and finish: report or ask (see STUCK). The last
        failure is repeated in the note: a small model reports what the note says, and
        without it may invent a result the failed step never gave."""
        content = STUCK.format(reason=STUCK_REASONS[reason])
        if failure.strip():
            content += (STUCK_REVIEW if reason == "review_failed" else STUCK_FAILURE).format(output=failure.strip())
        note = Message(role="note", kind="stuck", detail={"reason": reason}, content=content)
        if after is not None:
            self._add_note(chat, after, note)
        else:
            chat.messages.append(note)
            self._touch(chat)

    def _handoff(self, chat: Chat, result: CheckResult, repro: dict[str, str] | None = None) -> None:
        """An unsolved check goes back to the model, with the last failure, to debug with
        the tools like a developer would (read, run, edit, run again). A repair's handoff
        keeps what the repair found (`repro`: its folder, command and the failing checks)."""
        output = "\n".join(result.output.strip().splitlines()[-25:])
        reason = HANDOFF_REASONS.get(result.problem, result.problem)
        command = result.command.replace("{port}", "<a free port>") if result.server else result.command
        note = Message(
            role="note", kind="handoff", detail={"reason": result.problem, "command": result.command, **(repro or {})},
            content=(HANDOFF_SERVER if result.server else HANDOFF).format(reason=reason, command=command, output=output),
        )  # fmt: skip
        self._add_note(chat, result.answer, note)

    async def _reply_of(self, chat: Chat, answer: Message, request: str) -> guided.Waiting | None:
        """What words that end a step do: wait on the user (a question in words, in place
        of ask_user), or go on with the work (it says so and called nothing: it stopped).
        None when unknown or not asked: an answer, as before.

        One short request, only where it can matter: words with a question mark, or words
        in a chat that works on files (a project's, or one where tools ran; a call the user
        refused did nothing). A plain answer in a plain chat costs nothing extra: a small
        model judged one "going on" after a refused list_dir (Qwen3 1.7B)."""
        base_url = self._base_url()
        if answer.status != "done" or answer.kind or base_url is None or not answer.content.strip():
            return None
        works = bool(chat.project) or any(
            c.status != "rejected" for m in chat.messages if m is not answer for c in m.tool_calls
        )
        if not (guided.may_ask(answer.content) or works):
            return None
        async with self._client_factory() as client:
            try:
                reply = await guided.read_reply(client, base_url, request, answer.content)
            except (guided.GuidedError, httpx.HTTPError):
                return None
        if self._policy is None:
            reply = replace(reply, goes_on=False)  # no tools: words are all it has
        return reply

    async def _supervise(
        self, chat: Chat, answer: Message, touched: dict[Path, str | None], repair: str = ""
    ) -> supervisor.Review | None:
        """Review the task's work with a fresh context (agent/supervisor.py). A review that
        passes, or could not be made, is shown and not sent to the model; one that blocks
        is returned for the caller to hand back. `repair`: the command of the check that
        showed the problem, when the task is a repair."""
        policy = self._policy_for(chat.id)
        base_url = self._base_url()
        if policy is None or base_url is None:
            return None
        top = policy.base or policy.home
        changed = [supervisor.Changed(path, policy.show(path), before) for path, before in touched.items()]
        root = policy.base or _project_root(next(iter(touched)), policy.home)
        asked = [m.content for m in chat.messages if m.role == "user" and m.content.strip()]
        requests = asked[:1] + asked[1:][-(REVIEW_REQUESTS - 1) :] if len(asked) > REVIEW_REQUESTS else asked
        plan = taskplan.latest(self._current(chat))
        terms = await self._contract(chat, answer, asked[-1] if asked else "", show=False)
        items = terms.done_when if terms is not None else ()
        message, unseen = supervisor.prompt(
            requests, self._rules.get(chat.id, ""), changed, _listing(root) if root else [], answer.content, top,
            supervisor.budget(self._context()), plan=taskplan.render(plan) if plan else "", contract=items,
            repair=repair,
        )  # fmt: skip
        before = self._stage(chat, "reviewing")
        by: dict[str, str] = {}  # who reviewed, for the note: a stronger model, or none said
        session = self._reviewer() if self._reviewer is not None else nullcontext(None)
        try:
            try:
                helper = await _entered(session)
            except ReviewerError as exc:  # the main model runs again: it reviews instead
                log.warning("the reviewer did not start: %s", exc)
                helper, session, by = None, nullcontext(None), {"reviewer_failed": str(exc)[:200]}
            try:
                if helper is not None:
                    by = {"reviewer": helper.name}
                    if helper.context != self._context():
                        message, unseen = supervisor.prompt(
                            requests, self._rules.get(chat.id, ""), changed, _listing(root) if root else [],
                            answer.content, top, supervisor.budget(helper.context),
                            plan=taskplan.render(plan) if plan else "", contract=items, repair=repair,
                        )  # fmt: skip
                url = helper.base_url if helper is not None else base_url
                async with self._client_factory() as client:
                    parsed = frozenset(c.shown for c in changed if supervisor.parses(c.path))
                    texts = {c.shown: text for c in changed if (text := _read_text(c.path)) is not None}
                    found = await supervisor.review(
                        client, url, message, unseen, self._language, parsed, texts, contract=items
                    )
            finally:
                await _closed(session)
            task = self._running
            if task is not None and task.chat_id == chat.id:
                task.reviewed = True  # attempted is not reviewed; only a usable verdict counts
                self.tasks.save()
                self._publish_tasks()
        except (structured.StructuredError, httpx.HTTPError) as exc:
            # Said, never a silent pass: the result was not reviewed.
            self._add_note(chat, answer, Message(
                role="note", kind="supervisor", detail={"failed": str(exc)[:200], **by},
            ))  # fmt: skip
            return None
        finally:
            self._stage(chat, before)
        found.by = by.get("reviewer", "")
        if not found.blocking:
            self._add_note(chat, answer, Message(
                role="note", kind="supervisor",
                detail={"review": json.dumps(found.view(), ensure_ascii=False), **by},
            ))  # fmt: skip
        return found

    async def _review_round(
        self, chat: Chat, answer: Message, touched: dict[Path, str | None], reviews: int, repair: str = ""
    ) -> tuple[int, str, bool]:
        """The supervisor's round at the end of work that changed code, the model's or the
        app's own (a build, a repair): the same review for both. What blocks goes back to
        the model as a note; after MAX_REVIEWS rounds it must report instead. Returns the
        rounds so far, the stuck reason ("review_failed" or "") and whether the work goes on."""
        if not (self._supervise_on and touched):
            return reviews, "", False
        found = await self._supervise(chat, answer, touched, repair)
        reviews += 1
        if found is None or not found.blocking:
            return reviews, "", False
        review = json.dumps(found.view(), ensure_ascii=False)
        if reviews < MAX_REVIEWS:
            self._add_note(chat, answer, Message(
                role="note", kind="supervisor", content=found.note(), detail={"review": review, "round": str(reviews)},
            ))  # fmt: skip
            return reviews, "", True
        self._add_note(chat, answer, Message(
            role="note", kind="supervisor", detail={"review": review, "round": str(reviews)},
        ))  # fmt: skip
        self._stuck(chat, "review_failed", failure=found.summary())
        return reviews, "review_failed", True

    def _app_changes(self, chat: Chat, changed: builtins.list[Path], touched: dict[Path, str | None]) -> None:
        """The files the app's own steps changed in this task (a build, a repair's fixes)
        count as the task's changes: to check and review as the model's would be."""
        for message in self._current(chat):
            for call in message.tool_calls:
                if call.app and call.change is not None and call.change.status == "applied":
                    try:
                        path = Path(self.changes.get(call.change.id).path)
                    except ChangeError:
                        continue
                    if path not in changed:
                        self._record_change(chat, call, changed, touched)

    def _mark_question(self, chat: Chat, answer: Message, reply: guided.Waiting | None) -> None:
        """Last words that wait on the user become the question, with options, so the
        task is known to wait for the user."""
        if reply is None or not reply.waits or answer.kind:
            return
        answer.kind, answer.options = "question", list(reply.options)
        self._save(chat)
        self._publish_message(chat, answer)

    def _question(self, chat: Chat, answer: Message, call: ToolCall) -> None:
        """The model asks the user: the question becomes the message, with its options as
        buttons; the user's reply continues the task as the next message."""
        try:
            args = json.loads(call.arguments or "{}")
        except ValueError:
            args = {}
        if not isinstance(args, dict):
            args = {}
        answer.tool_calls = []
        answer.kind = "question"
        answer.content = str(args.get("question") or "").strip() or answer.content.strip()
        options = args["options"] if isinstance(args.get("options"), list) else []
        answer.options = [str(o).strip() for o in options if str(o).strip()][:4]
        self._save(chat)
        self._publish_message(chat, answer)

    async def _verify(
        self, chat: Chat, answer: Message, request: str, changed: builtins.list[Path], repro: tuple[Path, str] | None = None
    ) -> CheckResult | None:
        """Check a project whose code the task changed, the same way a built project is
        checked. A repair is checked with the command that showed its problem. None when
        there is nothing to check: no code changed, or it is not inside a project (no
        manifest, no .git). An unknown toolchain is checked too: the command comes from the
        request or the files, and the trial run needs no recipe."""
        policy = self._policy_for(chat.id)
        base_url = self._base_url()
        code = [p for p in dict.fromkeys(changed) if p.suffix in facts.CODE_SUFFIXES or p.name in _manifests()]
        if policy is None or base_url is None or not code:
            return None
        root: Path | None
        if repro is not None and any(p.is_relative_to(repro[0]) for p in code):
            root, command = repro
            relative = [p.relative_to(root).as_posix() for p in code if p.is_relative_to(root)]
            files = [guided.PlannedFile(path, "") for path in relative]
            known = self._known_check(chat)  # a preview's command starts a server
            plan = guided.Plan(folder=policy.show(root), files=files, start=command, kind="server" if known else "program")
            ran = known is not None and known.ran and not any(p.name in _manifests() for p in code)
            async with self._client_factory() as client:
                written = {path: _read_text(root / path) or "" for path in relative}
                return await self._guided_check(chat, answer, client, base_url, request, plan, written, ran=ran)
        root = _project_root(code[0], policy.home)
        if root is None and policy.base is not None and code[0].is_relative_to(policy.base):
            root = policy.base  # a project's chat: its folder is the project, manifest or not
        if root is None:
            return None
        listing = _listing(root)
        relative = [p.relative_to(root).as_posix() for p in code if p.is_relative_to(root)]
        async with self._client_factory() as client:
            try:
                plan = await guided.verify_plan(client, base_url, request, policy.show(root), listing, relative)
            except guided.GuidedError:
                # No plan: checked anyway with what the files show (dependencies, the
                # toolchain's check and start), never left unchecked in silence.
                files = [guided.PlannedFile(path, "") for path in relative]
                plan = guided.Plan(folder=policy.show(root), files=files, start="", kind="program")
            written = {path: _read_text(root / path) or "" for path in relative}
            return await self._guided_check(chat, answer, client, base_url, request, plan, written)

    def _payload(self, chat: Chat, policy: Policy | None, thinking: bool, choice: str | None) -> dict:
        """A step's request: the chat's history and the task's tools (the prefix the cache keys on)."""
        payload: dict = {
            "messages": history(chat, policy, self._language, self._about(), self._scope(chat), self._rules.get(chat.id, "")),
            "stream": True,
            "cache_prompt": True,
            "chat_template_kwargs": {"enable_thinking": thinking},
            "stream_options": {"include_usage": True},
        }
        if policy:
            payload["tools"] = STEP_SPECS + [tool.spec() for tool in self._mcp.get(chat.id, {}).values()]
            if choice:
                payload["tool_choice"] = choice
        if choice == "none" or not policy:
            payload["max_tokens"] = WORDS_MAX_TOKENS
        return payload

    async def _stream(
        self,
        chat: Chat,
        answer: Message,
        thinking: bool,
        watch_repeats: bool = True,
        choice: str | None = None,
        copies: bool = False,
    ) -> None:
        """One model reply into `answer`. `choice` is the tool choice: "auto" for a step (a
        tool call, or words that answer), "none" for the final words. The tools are always listed, so every
        request of a task shares the same prompt prefix and the cache holds.
        `watch_repeats`: stop an answer that starts like an earlier one; `copies`: one that
        has a whole sentence of an earlier one (`_copied`). Either is cut (`repeat`)."""
        policy = self._policy_for(chat.id)
        payload = self._payload(chat, policy, thinking, choice)
        pending_content: list[str] = []
        pending_reasoning: list[str] = []
        last_flush = 0.0

        def flush(force: bool = False) -> None:
            nonlocal last_flush
            now = time.monotonic()
            if not force and now - last_flush < DELTA_INTERVAL:
                return
            if pending_content or pending_reasoning:
                self.bus.publish(
                    "delta",
                    chat_id=chat.id,
                    message_id=answer.id,
                    content="".join(pending_content),
                    reasoning="".join(pending_reasoning),
                )
                pending_content.clear()
                pending_reasoning.clear()
            last_flush = now

        # Answers to earlier requests: words said with a step of this one are part of its
        # answer (a refused call's words, said again as the answer, are no copy).
        at = next((i for i, m in enumerate(chat.messages) if m is answer), len(chat.messages))
        turn = max((i for i, m in enumerate(chat.messages[:at]) if m.role == "user"), default=0)
        said = [m.content for m in chat.messages[:turn] if m.role == "assistant" and m.content]
        narration = policy is not None and choice != "none"  # telling of calls needs calls to make
        earlier = {_probe(text) for text in said}
        earlier.discard("")
        said_flat = [" ".join(text.split()) for text in said]
        calls: dict[int, ToolCall] = {}
        try:
            base_url = self._base_url()
            if base_url is None:
                raise ChatError("the model stopped")
            async with self._client_factory() as client:
                for attempt in range(2):
                    async with client.stream("POST", f"{base_url}/v1/chat/completions", json=payload) as response:
                        if response.status_code != 200:
                            body = (await response.aread()).decode(errors="replace")[:300]
                            if not attempt and _too_long(response.status_code, body) and self._shorten_if_full(chat, True):
                                # The prompt outgrew the context (a big write since the last
                                # step): shortened, sent again; never a task ended by it.
                                payload["messages"] = history(
                                    chat, policy, self._language, self._about(), self._scope(chat),
                                    self._rules.get(chat.id, ""),
                                )  # fmt: skip
                                continue
                            raise ChatError(f"model server answered HTTP {response.status_code}: {body}")
                        async for line in response.aiter_lines():
                            if not line.startswith("data: "):
                                continue
                            data = line[6:].strip()
                            if data == "[DONE]":
                                break
                            chunk = json.loads(data)
                            for part_of in chunk.get("choices") or []:
                                delta = part_of.get("delta") or {}
                                if delta.get("content"):
                                    answer.content += delta["content"]
                                    pending_content.append(delta["content"])
                                    if watch_repeats and _probe(answer.content) in earlier:
                                        raise _Repeat
                                    # A sentence ended in this piece (its end may be the piece's first space).
                                    ended = _SENTENCE_END.search(answer.content[-len(delta["content"]) - 1 :])
                                    if ended and copies and _copied(answer.content, said_flat):
                                        raise _Repeat("copied")
                                    cut = _looping(answer.content) if ended else None
                                    if cut is None and _grew_past(answer.content, delta["content"]):
                                        cut = repeating(answer.content)
                                    if cut is not None:
                                        answer.content = answer.content[:cut].rstrip()
                                        raise _Looped
                                    told = _narrating(answer.content, NARRATED_CUT) if ended and narration and not calls else None
                                    if told is not None:
                                        answer.content = answer.content[:told].rstrip()
                                        raise _Narrated
                                if delta.get("reasoning_content"):
                                    answer.reasoning += delta["reasoning_content"]
                                    pending_reasoning.append(delta["reasoning_content"])
                                    if _grew_past(answer.reasoning, delta["reasoning_content"]):
                                        cut = repeating(answer.reasoning)
                                        if cut is not None:
                                            answer.reasoning = answer.reasoning[:cut].rstrip()
                                            raise _Looped
                                if part_of.get("finish_reason") == "length":
                                    answer.kind, answer.detail = "cut", {"reason": "length"}
                                for part in delta.get("tool_calls") or []:
                                    if part.get("index", 0) >= MAX_STEP_CALLS:
                                        raise _TooManyCalls
                                    call = calls.setdefault(part.get("index", 0), ToolCall(id="", name=""))
                                    call.id = part.get("id") or call.id
                                    function = part.get("function") or {}
                                    call.name += function.get("name") or ""
                                    piece = function.get("arguments") or ""
                                    call.arguments += piece
                                    if piece and _grew_past(call.arguments, piece):
                                        cut = repeating(call.arguments, whole=True)
                                        if cut is not None:
                                            call.arguments = call.arguments[:cut]  # not run: LOOP_CALL
                                            raise _Looped
                            if chunk.get("timings"):
                                answer.stats = _stats(chunk["timings"])
                            flush()
                    break
            if copies and _copied(answer.content + "\n", said_flat):  # its last sentence, now finished
                raise _Repeat("copied")
            leaked = _leaked_call(answer.content) if policy and choice != "none" and not calls else None
            if leaked is not None:
                # A call written as text (the server did not parse the model's format): made.
                name, arguments = leaked
                calls[0] = ToolCall(id="", name=name, arguments=json.dumps(arguments, ensure_ascii=False))
                answer.content = ""
            for index in sorted(calls):
                call = calls[index]
                call.id = call.id or _id()
                answer.tool_calls.append(call)
            answer.status = "done"
            told = _narrating(answer.content) if narration and not answer.tool_calls else None
            if told is not None and not _written_calls(answer.content):
                answer.content = answer.content[:told].rstrip()
                answer.kind, answer.detail = "cut", {"reason": "narrated"}
        except asyncio.CancelledError:
            answer.status = "stopped"
            raise
        except _Repeat as repeat:
            answer.status, answer.repeat = "stopped", True
            if repeat.args:
                answer.detail = {"repeat": repeat.args[0]}
        except _TooManyCalls:
            answer.status, answer.kind, answer.detail = "done", "cut", {"reason": "calls"}
            for index in sorted(calls):
                calls[index].id = calls[index].id or _id()
            answer.tool_calls += [calls[i] for i in sorted(calls) if calls[i].name]
        except _Narrated:
            answer.status, answer.kind, answer.detail = "done", "cut", {"reason": "narrated"}
        except _Looped:
            # Small models fall into a loop and repeat a paragraph until the context ends
            # (Qwen3 1.7B: one answer, forever). What came before the loop is the answer.
            answer.status, answer.kind, answer.detail = "done", "cut", {"reason": "loop"}
            answer.tool_calls += [calls[i] for i in sorted(calls) if calls[i].name]
        except (httpx.HTTPError, ChatError, ValueError) as exc:
            answer.status = "error"
            answer.error = str(exc) or type(exc).__name__
        finally:
            flush(force=True)
            if answer.content:
                answer.content = _clean(answer.content)
            self._save(chat)
            self._publish_message(chat, answer)

    def _policy_for(self, chat_id: str) -> Policy | None:
        if self._policy is None:
            return None
        chat = self._chats.get(chat_id)
        found = self._project_of(chat) if chat is not None else None
        base = Path(found[0].path) if found is not None else None
        return replace(
            self._policy(), granted_once=frozenset(self._granted.get(chat_id, ())), base=base,
            start=self._starts.get(chat_id),
        )  # fmt: skip

    async def _ask(self, chat: Chat, answer: Message, call: ToolCall) -> Decision:
        """Show the request in the chat and wait for the user's decision. For changes and
        commands, "always" means: allow everything else in this task without asking. The
        call keeps who allowed it (`ToolCall.approved`)."""
        acting = call.change is not None or call.command is not None or call.web is not None or call.mcp is not None
        if self._auto_decide is not None:
            decision = self._auto_decide(call)
        elif acting and chat.id in self._auto_approve:
            call.approved = "task"
            return "approve"
        else:
            call.status = "awaiting"
            self._save(chat)
            self._publish_message(chat, answer)
            future: asyncio.Future[Decision] = asyncio.get_running_loop().create_future()
            self._approvals[call.id] = future
            before = self._stage(chat, "waiting")  # the queue waits too: see app/tasks.py
            try:
                decision = await future
                while self._restarting:  # answered while the model starts again: on once it is back
                    await asyncio.sleep(RESTART_POLL)
            finally:
                self._approvals.pop(call.id, None)
                self._stage(chat, before)
            if acting and decision == "always":
                self._auto_approve.add(chat.id)
        if decision != "reject":
            call.approved = "once" if decision == "approve" else "task" if acting and decision == "always" else "always"
        return decision

    def _rule_scope(self, chat: Chat, place: Path, policy: Policy) -> Path | None:
        """Where a rule made from a command card counts: the chat's project when the command
        ran in it, else the folder it ran in (after any `cd`), in the home folder or not
        (/tmp/scratch); None (everywhere) only for the home folder or the disk's root, where a
        rule for one folder would mean every folder anyway."""
        found = self._project_of(chat)
        project = Path(found[0].path).resolve() if found is not None else None
        folder = project if project is not None and (place == project or project in place.parents) else place
        if folder == policy.home or folder == Path(folder.anchor):
            return None
        return folder

    def _finish(self, chat: Chat, answer: Message, call: ToolCall, status: str, output: str) -> None:
        call.status, call.output = status, output  # type: ignore[assignment]
        self._save(chat)
        self._publish_message(chat, answer)

    async def _guided(self, chat: Chat, answer: Message, request: str) -> CheckResult:
        """Create files step by step, the app leading (see agent/guided.py)."""
        policy = self._policy_for(chat.id)
        base_url = self._base_url()
        if policy is None or base_url is None:
            raise guided.GuidedError("no model or tools")
        async with self._client_factory() as client:
            # The model writing the files is told the instructions too (how the project is
            # built, its style); the app's own reading of the request stays on the words.
            rules = self._rules.get(chat.id, "")
            brief = f"{request}\n\n{rules}" if rules else request
            try:
                plan = await guided.make_plan(client, base_url, brief, str(policy.home), self._language)
            except httpx.HTTPError as exc:
                raise guided.GuidedError(str(exc)) from exc
            plan = guided.settle_folder(plan, request, str(policy.home))  # the folder the user named
            answer.content = guided.outline(plan)
            self._publish_message(chat, answer)
            # Before the first file: the user sees what will count as done, and can change it.
            await self._contract(chat, answer, request)
            written: dict[str, str] = {}
            for file in plan.files:
                content = await self._guided_write(chat, answer, client, base_url, brief, plan, file, written)
                if content is not None:
                    written[file.path] = content
            result = await self._guided_check(chat, answer, client, base_url, request, plan, written)
        result.answer.status = "done"
        self._save(chat)
        self._publish_message(chat, result.answer)
        return result

    async def _tool(self, chat: Chat, answer: Message, name: str, **arguments: str) -> ToolCall:
        """Add a tool call the app itself makes, and run it (with the usual approval)."""
        call = ToolCall(id=_id(), name=name, arguments=json.dumps(arguments, ensure_ascii=False), app=True)
        answer.tool_calls.append(call)
        await self._run_one(chat, answer, call)
        return call

    async def _guided_write(
        self, chat: Chat, answer: Message, client: httpx.AsyncClient, base_url: str, request: str,
        plan: guided.Plan, file: guided.PlannedFile, written: dict[str, str],
    ) -> str | None:  # fmt: skip
        """Write one planned file: generate, check, repair, then the approval card.
        Returns the content if it was written."""
        path = guided.target_path(plan, file)
        call = ToolCall(id=_id(), name="write_file", arguments=json.dumps({"path": path}, ensure_ascii=False), app=True)
        answer.tool_calls.append(call)
        self._publish_message(chat, answer)  # a "writing..." card while the model works
        try:
            content = await guided.write_file(client, base_url, request, plan, file, written)
            for _ in range(guided.REPAIRS):
                problem = guided.problems(file.path, content)
                if problem is None:
                    break
                content = await guided.repair_file(client, base_url, file, content, problem)
        except guided.GuidedError as exc:
            self._finish(chat, answer, call, "error", f"Error: {exc}.")  # never left "writing..."
            raise
        call.arguments = json.dumps({"path": path, "content": content}, ensure_ascii=False)
        await self._run_one(chat, answer, call)
        return content if call.status == "done" else None

    async def _usage_script(
        self, chat: Chat, answer: Message, client: httpx.AsyncClient, base_url: str, request: str,
        plan: guided.Plan, chain: toolchains.Toolchain, written: dict[str, str],
    ) -> bool:  # fmt: skip
        """Write a library's usage script (guided.usage_script) as a card like any write.
        False only when the user said no; a script the model could not write is said on
        its card, and the library stays checked by loading it."""
        path = guided.target_path(plan, guided.PlannedFile(chain.usage, "a script that uses the library"))
        call = ToolCall(id=_id(), name="write_file", arguments=json.dumps({"path": path}, ensure_ascii=False), app=True)
        answer.tool_calls.append(call)
        self._publish_message(chat, answer)  # a "writing..." card while the model works
        contract = self._contract_shown(chat)
        command = chain.use.replace("{python}", "python").replace("{file}", chain.usage)
        try:
            script = await guided.usage_script(
                client, base_url, request, contract.done_when if contract else (), written, chain.usage, command
            )  # fmt: skip
        except (guided.GuidedError, httpx.HTTPError) as exc:
            self._finish(chat, answer, call, "error", f"Error: {exc}.")
            return True
        if not script.strip():
            self._finish(chat, answer, call, "error", "Error: the model wrote no script.")
            return True
        call.arguments = json.dumps({"path": path, "content": script}, ensure_ascii=False)
        await self._run_one(chat, answer, call)
        if call.status == "done":
            written[chain.usage] = script
        return call.status != "rejected"

    async def _guided_check(
        self, chat: Chat, answer: Message, client: httpx.AsyncClient, base_url: str, request: str,
        plan: guided.Plan, written: dict[str, str], *, ran: bool = False,
    ) -> CheckResult:  # fmt: skip
        """The task's check stage: see `_check_and_debug`."""
        before = self._stage(chat, "checking")
        try:
            return await self._check_and_debug(chat, answer, client, base_url, request, plan, written, ran=ran)
        finally:
            self._stage(chat, before)

    async def _check_and_debug(
        self, chat: Chat, answer: Message, client: httpx.AsyncClient, base_url: str, request: str,
        plan: guided.Plan, written: dict[str, str], *, ran: bool = False,
    ) -> CheckResult:  # fmt: skip
        """Check the written project the same way for every language, and debug it.

        Each round runs these steps until one fails: install the dependencies (when the
        manifest is new or changed), the toolchain's static check, then a trial run that
        starts the program as its user would and uses it (agent/trial.py). A failure gets
        an exact fix when there is one (install the missing package, correct an import of
        the project's own code); otherwise the model reads it with facts about the project
        and its earlier attempts, states the cause and picks one action. The diagnosis note
        shows all of it: what failed, what Meitapo found itself, what the model saw and
        chose. Stops when everything passes, or unsolved (CheckResult.problem) when the same
        failure comes back, a fix would change nothing or cannot be applied, or FIX_ROUNDS
        run out; the caller then hands the task to the model's own tool loop."""
        policy = self._policy_for(chat.id)
        assert policy is not None
        folder = plan.folder or "~"
        root = policy.locate(folder)
        chain = toolchains.detect([f.path for f in plan.files]) or toolchains.detect(_listing(root))
        start = guided.start_command(plan, chain)
        kind = guided.program_kind(plan, chain)
        seen: set[str] = set()
        setups: set[str] = set()  # manifest contents the setup ran with
        installs: set[str] = set()
        tried: list[str] = []  # the model's earlier attempts and how they ended, for the next diagnosis
        refused = 0  # fixes refused (no change, a changed check, an undone fix): the first gets another round
        before: dict[Path, str] = {}  # each file a fix of this check changed (where it lies) -> its content before
        # Their contents when the check failed, since the surroundings last changed: after an install, a command
        # or another start command, the files as they were may be the right ones.
        failed_states: list[dict[Path, str]] = []
        used = False  # a library's usage script was asked for (once)
        if ran and chain and chain.manifest:  # it has started here: its dependencies are installed
            setups.add(_read_text(root / chain.manifest) or "")
        for round_ in range(guided.FIX_ROUNDS + 1):
            failed: ToolCall | None = None
            outcome: trial.TrialResult | None = None
            manifest = _read_text(root / chain.manifest) if chain and chain.manifest else None
            if chain and chain.setup and manifest is not None and manifest not in setups:
                setups.add(manifest)
                call = await self._tool(chat, answer, "run_command", command=toolchains.fill(chain.setup, root, chain), cwd=folder)
                if call.status == "rejected" or (call.command and call.command.status == "timeout"):
                    return CheckResult(answer)
                failed = call if _failed(call) else None
                failed_states.clear()
            if failed is None and chain and chain.check:
                command = toolchains.local_command(toolchains.fill(chain.check, root, chain), root, chain)
                call = await self._tool(chat, answer, "run_command", command=command, cwd=folder)
                if call.status == "rejected" or (call.command and call.command.status == "timeout"):
                    return CheckResult(answer)
                failed = call if _failed(call) else None
            usage = chain.usage if chain and chain.use else ""
            own = [path for path in written if path != usage]
            modules = guided.library_modules(own) if kind == "library" and chain and chain.load else []
            if failed is None and chain and modules:
                # A library has no program to start: it is loaded as its user would load it
                # (deskflow-mini: an __init__ importing a class from the wrong module passed
                # as "done" with nothing run).
                command = toolchains.local_command(toolchains.fill(chain.load, root, chain, modules=", ".join(modules)), root, chain)
                call = await self._tool(chat, answer, "run_command", command=command, cwd=folder)
                if call.status == "rejected" or (call.command and call.command.status == "timeout"):
                    return CheckResult(answer)
                failed = call if _failed(call) else None
            if failed is None and chain and modules and usage and (usage in written or not used):
                # Loading runs none of its functions: it is also used, by a script the model
                # writes from the request (deskflow-mini, Qwen3.5 9B: a method calling an
                # attribute that does not exist imported fine and failed every rule).
                used = True
                if usage not in written and not await self._usage_script(chat, answer, client, base_url, request, plan, chain, written):
                    return CheckResult(answer)  # the user said no to the script
                if usage in written:
                    command = toolchains.local_command(toolchains.fill(chain.use, root, chain, file=usage), root, chain)
                    call = await self._tool(chat, answer, "run_command", command=command, cwd=folder)
                    if call.status == "rejected" or (call.command and call.command.status == "timeout"):
                        return CheckResult(answer)
                    failed = call if _failed(call) else None
            if failed is None and start and kind != "library":
                if _served_before(chat, start):
                    kind = "server"  # it served: passing without serving is not passing
                outcome = await self._trial(chat, answer, start, root, chain, kind)
                if outcome is None:
                    return CheckResult(answer)  # the user said no
                if outcome.skipped:
                    self._add_note(chat, answer, Message(role="note", kind="unchecked", content=TRIAL_SKIPPED))
                    return CheckResult(answer)
                if outcome.ok:
                    if outcome.url:
                        self._remember_start(chat, root, chain, start)
                    self._run_hint(chat, answer, folder, root, chain, start, outcome)
                    return CheckResult(answer, reached=frozenset(outcome.requests))
            if failed is None and outcome is None:
                if not start and kind != "library":
                    self._add_note(chat, answer, Message(role="note", kind="unchecked", content=UNCHECKED))
                return CheckResult(answer)  # everything passed (or there is nothing to run)
            if failed is not None:
                assert failed.command is not None
                command, output = failed.command.command, failed.command.output
                signature = guided.error_signature(output)
            else:
                assert outcome is not None
                command, output, signature = start, outcome.report(), outcome.signature()
            server = outcome is not None and (kind == "server" or outcome.url is not None)
            failed_states.append({path: _read_text(path) or "" for path in before})

            # Exact fixes: no model needed.
            package = toolchains.missing_package(chain, output, root) if chain and chain.install else None
            if chain and package and package not in installs:
                installs.add(package)
                install = await self._tool(
                    chat, answer, "run_command", command=toolchains.install_command(chain, root, package), cwd=folder
                )  # fmt: skip
                if install.status == "done":
                    failed_states.clear()
                    continue
                if not _failed(install):
                    return CheckResult(answer)  # the user said no, or it timed out
                assert install.command is not None
                command, output, server = install.command.command, install.command.output, False
                signature = guided.error_signature(output)
            fix = await asyncio.to_thread(guided.fix_import, output, root)
            if fix is not None:
                detail = {"names": ", ".join(fix.names), "wrong": fix.wrong, "right": ", ".join(fix.right)}
                self._add_note(chat, answer, Message(role="note", kind="import_fix", detail=detail))
                answer = self._next_answer(chat)
                call = await self._tool(chat, answer, "write_file", path=_inside(folder, fix.path), content=fix.content)
                if call.status != "done":
                    return CheckResult(answer)
                written[fix.path] = fix.content
                continue

            if signature in seen:
                return CheckResult(answer, "same_failure", command, output, server=server)
            if round_ == guided.FIX_ROUNDS:
                return CheckResult(answer, "out_of_rounds", command, output, server=server)
            seen.add(signature)
            # The diagnosis shows between the failure and the fix, from the moment the model
            # starts on it (on a slow machine that takes minutes), with what it is given.
            files = await asyncio.to_thread(_diagnosis_files, root, written, output, command)
            known = await asyncio.to_thread(_known_facts, root, output)
            note = Message(role="note", kind="diagnosis", status="streaming", detail={
                "round": str(round_ + 1), "rounds": str(guided.FIX_ROUNDS), "command": command,
                "error": _tail(output, 15), "facts": known.strip(), "files": ", ".join(files), "tried": str(len(tried)),
            })  # fmt: skip
            self._add_note(chat, answer, note)
            try:
                room = max(guided.CONTEXT_BUDGET, min(guided.CONTEXT_MOST, supervisor.budget(self._context()) // 3))
                remedy = await guided.think_fix(
                    client, base_url, request, command, output, files, self._language, known, tuple(tried), room
                )
            except (guided.GuidedError, httpx.HTTPError):
                remedy = guided.Remedy(cause="", action="give_up")
            finally:
                note.status = "done"  # also when stopped: no endless "working it out"
                self._publish_message(chat, note)
            if remedy.action == "run_command" and failed is None and command == start:
                if again := guided.in_another_setting(remedy.command, start, root):
                    remedy = replace(remedy, action="change_start", command=again)  # so the next check runs it
            note.content = remedy.cause
            target = remedy.command if remedy.action in ("run_command", "change_start") else remedy.path
            note.detail |= {"action": remedy.action, "target": target, "old": remedy.old, "new": remedy.new}
            self._save(chat)
            self._publish_message(chat, note)
            attempt = f"{remedy.action} {target}".strip() + (f" ({remedy.cause})" if remedy.cause else "")
            if remedy.action == "change_start" and remedy.command.strip():
                start = remedy.command.strip()  # the next trial shows it
                failed_states.clear()
                tried.append(f"{attempt}: then `{command}` was replaced")
                answer = self._next_answer(chat)
                continue
            content = self._remedy_content(policy, folder, remedy)
            if content is None and not (remedy.action == "run_command" and remedy.command):
                note.detail |= {"outcome": "no_fix"}
                self._publish_message(chat, note)
                return CheckResult(answer, "no_fix", command, output, server=server)  # gave up, or it cannot be applied
            path = _inside(folder, remedy.path)
            if content is not None:
                try:
                    located = policy.locate(path)
                    current = _read_text(located)
                except PathError:
                    located, current = None, None
                checks = guided.failed_checks(output, root)
                checks.pop(usage, None)  # the usage script is the model's code, not the user's check
                line = _changed_check(located, root, content, checks)
                if located is not None:  # else the write is refused
                    before.setdefault(located, current or "")
                after = {p: content if p == located else _read_text(p) or "" for p in before}
                undone = any(all(state.get(p, before[p]) == after[p] for p in before) for state in failed_states)
                # Refused: a fix that "passes" by changing the check, a file written out unchanged, and one
                # that puts the files back as they were when the check failed (small models do all three).
                # The first refusal gets another round, told why (the same failure is not a repeat then);
                # the second ends it.
                refusal = "check_edit" if line is not None else "no_change" if content == current else "reverts" if undone else ""
                if refusal:
                    note.detail |= {"outcome": refusal}
                    self._publish_message(chat, note)
                    refused += 1
                    if refused > 1 or round_ == guided.FIX_ROUNDS - 1:
                        return CheckResult(answer, refusal, command, output, server=server)
                    why = {
                        "check_edit": f"it changed the check that failed (`{line}`); the check is right",
                        "no_change": "it changed nothing",
                        "reverts": "it puts the files back as they were when the check failed",
                    }[refusal]
                    tried.append(f"{attempt}: refused, {why}")
                    seen.discard(signature)
                    answer = self._next_answer(chat)
                    continue
            answer = self._next_answer(chat)
            if content is not None:
                call = await self._tool(chat, answer, "write_file", path=path, content=content)
                if call.status == "done":
                    written[remedy.path] = content
            else:
                call = await self._tool(
                    chat, answer, "run_command", command=toolchains.local_command(remedy.command, root, chain), cwd=folder
                )  # fmt: skip
                if call.status == "done":
                    failed_states.clear()
            tried.append(f"{attempt}: {'applied' if call.status == 'done' else 'failed: ' + _tail(call.output, 3)}")
        return CheckResult(answer)

    async def _trial(
        self, chat: Chat, answer: Message, start: str, root: Path, chain: toolchains.Toolchain | None, kind: str
    ) -> trial.TrialResult | None:
        """A trial run as a command card: it starts a program, so the user approves it
        like any command. None if the user said no."""
        policy = self._policy_for(chat.id)
        assert policy is not None
        call = ToolCall(id=_id(), name="trial_run", arguments=json.dumps({"command": start}, ensure_ascii=False), app=True)
        # It runs the program in a copy, in the sandbox where there is one: only the copy is writable.
        found = await asyncio.to_thread(self._sandbox_result)
        call.command = CommandView(command=start, cwd=policy.show(root), **self._sandbox_state(found))
        answer.tool_calls.append(call)
        self._doing(chat, call)
        try:
            if await self._ask(chat, answer, call) == "reject":
                call.command = call.command.model_copy(update={"status": "rejected"})
                self._finish(chat, answer, call, "rejected", _not_allowed("the trial run"))
                return None
            call.status = "running"
            call.command = call.command.model_copy(update={"status": "running"})
            self._publish_message(chat, answer)
            started = time.monotonic()
            outcome = await asyncio.to_thread(
                trial.trial, start, root, kind, chain.bin if chain else "",
                confine=lambda copy: sandbox.confine(found, policy, copy, project=False),
            )  # fmt: skip
        except asyncio.CancelledError:
            call.command = call.command.model_copy(update={"status": "rejected"})
            self._cut_short(chat, answer, call)
            raise
        report = outcome.report()
        seconds = round(time.monotonic() - started, 1)
        update = {"status": "done", "exit_code": 0 if outcome.ok else 1, "output": report, "seconds": seconds}
        call.command = call.command.model_copy(update=update)
        self._finish(chat, answer, call, "done" if outcome.ok else "error", report)
        return outcome

    def _remember_start(
        self, chat: Chat, root: Path, chain: toolchains.Toolchain | None, start: str
    ) -> None:  # fmt: skip
        """A server's trial run passed with this command: the project's preview offers it (decision 103).
        Not for a folder of pages (the preview serves those itself, hiding what a bare file server would
        hand out), whatever toolchain its files look like."""
        project = self._project_of(chat)
        policy = self._policy_for(chat.id)
        if project is None or policy is None or (chain is not None and chain.id == "web") or launch.serves_files(start):
            return
        try:
            inside = root.relative_to(project_files.root_of(Path(project[0].path), policy)).as_posix()
        except (PathError, ValueError):
            return  # the program is outside the project's folder
        command = launch.localise(toolchains.local_command(start, root, chain))
        if inside != ".":
            command = f"cd {shlex.quote(inside)} && {command}"
        self.projects.set_start(project[0].id, command)

    def _run_hint(
        self, chat: Chat, answer: Message, folder: str, root: Path, chain: toolchains.Toolchain | None,
        start: str, outcome: trial.TrialResult,
    ) -> None:  # fmt: skip
        """After a passing trial: how the user starts the program themselves. A program
        that took its port from $PORT is shown with PORT=8000, so the address is known."""
        command, url = toolchains.local_command(start, root, chain), outcome.url or ""
        if url and (outcome.port_from_env or "{port}" in command):
            if "{port}" not in command:
                command = f"PORT=8000 {command}"
            command, url = command.replace("{port}", "8000"), re.sub(r":\d+$", ":8000", url)
        detail = {"folder": folder, "command": command, "url": url}
        opened = f", then open {url}" if url else ""
        self._add_note(chat, answer, Message(
            role="note", kind="run_hint", detail=detail, content=f"[Meitapo] To run it: cd {folder} && {command}{opened}.",
        ))  # fmt: skip

    def _add_note(self, chat: Chat, answer: Message, note: Message) -> None:
        """End the current message and show a note after it."""
        answer.status = "done"
        self._publish_message(chat, answer)
        chat.messages.append(note)
        self._touch(chat)

    def _next_answer(self, chat: Chat) -> Message:
        """A new message for the steps after a note."""
        answer = Message(role="assistant", status="streaming")
        chat.messages.append(answer)
        self._touch(chat)
        return answer

    @staticmethod
    def _remedy_content(policy: Policy, folder: str, remedy: guided.Remedy) -> str | None:
        """The file content a remedy asks for, or None: a replacement of a few lines
        (`old` -> `new`), or a whole file for a file that does not exist yet."""
        if remedy.action not in ("edit_file", "create_file") or not remedy.path:
            return None
        try:
            current = _read_text(policy.locate(_inside(folder, remedy.path)))
        except PathError:
            return None
        if remedy.action == "create_file" or current is None:
            body = remedy.content or remedy.new
            return guided.strip_fences(body, remedy.path) if body.strip() else None
        if remedy.old.strip():
            return guided.apply_edit(current, remedy.old, remedy.new)
        if remedy.new.strip():
            return guided.strip_fences(remedy.new, remedy.path)  # no `old`: the model rewrote the file
        return None

    async def _run_tools(self, chat: Chat, answer: Message) -> None:
        for call in list(answer.tool_calls):  # a copy: hooks add steps of the app's among them
            await self._run_one(chat, answer, call)

    async def _run_one(self, chat: Chat, answer: Message, call: ToolCall) -> None:
        """Run one tool call; if the user presses stop, record what was left undone."""
        self._doing(chat, call)
        try:
            await self._run_tool(chat, answer, call)
        except asyncio.CancelledError:
            if call.change and call.change.status == "pending":
                self.changes.reject(call.change.id)
                call.change = self._change_card(chat, self.changes.get(call.change.id))
            if call.access and call.access.status == "pending":
                call.access = call.access.model_copy(update={"status": "denied"})
            if call.command and call.command.status == "pending":
                call.command = call.command.model_copy(update={"status": "rejected"})
            if call.mcp and call.mcp.status in ("pending", "running"):
                call.mcp = call.mcp.model_copy(update={"status": "rejected"})
            self._cut_short(chat, answer, call)
            raise
        if call.name in WRITES and call.status == "done" and call.change is not None:
            await self._after_write(chat, answer, call)

    async def _after_write(self, chat: Chat, answer: Message, call: ToolCall) -> None:
        """The user's `after_write` hooks for the file written, shown after the write; a
        failure is told to the model in their result (the file stays written)."""
        try:
            path = Path(self.changes.get(call.change.id).path)  # type: ignore[union-attr]
        except ChangeError:
            return
        policy = self._policy_for(chat.id)
        shown = policy.show(path) if policy is not None else str(path)
        after = call
        for hook in userhooks.after_write(self._hooks(), path):
            after = (await self._run_hook(chat, answer, hook, userhooks.command_line(hook, path), after, shown))[0]

    async def _run_hook(
        self, chat: Chat, answer: Message, hook: userhooks.Hook, line: str | None, next_to: ToolCall | None,
        about: str = "", before: bool = False,
    ) -> tuple[ToolCall, bool, str]:
        """Run one hook as a step of the app's, beside `next_to` (after it, or `before`;
        None: after the last step). `line` None: the file's name cannot be passed safely.
        Returns its step, whether it failed, and what the model is told."""
        policy = self._policy_for(chat.id)
        folder = Path(hook.folder)
        shown = policy.show(folder) if policy is not None else hook.folder
        call = ToolCall(
            id=_id(), name=userhooks.TOOL, app=True, approved="always",
            arguments=json.dumps({"event": hook.event, "command": line or hook.command}, ensure_ascii=False),
            detail={"event": hook.event, "match": hook.match, "about": about},
            command=CommandView(command=line or hook.command, cwd=shown),
        )  # fmt: skip
        if next_to is None:
            answer.tool_calls.append(call)
        else:
            at = next(i for i, c in enumerate(answer.tool_calls) if c is next_to)
            answer.tool_calls.insert(at if before else at + 1, call)
        skipped = "unsafe_name" if line is None else "no_folder" if not folder.is_dir() else ""
        if skipped:  # nothing to fix in the work: the step says why it did not run (the UI, by code)
            why = {
                "unsafe_name": f"the name of {about} holds a character the shell would expand",
                "no_folder": f"its folder {shown} does not exist",
            }[skipped]
            said = f"The user's check `{line or hook.command}` did not run: {why}."
            call.detail = {**call.detail, "skipped": skipped}
            call.command = call.command.model_copy(update={"status": "done"})  # type: ignore[union-attr]
            self._finish(chat, answer, call, "error", said)
            return call, False, said
        assert line is not None
        # The user's check runs in the same sandbox as the commands: it runs what the model
        # wrote (a test suite, a linter plugin), though the user set the check (decision 93).
        found = await asyncio.to_thread(self._sandbox_result)
        confinement = sandbox.confine(found, policy, folder) if policy is not None else None
        call.command = call.command.model_copy(update=self._sandbox_state(found))  # type: ignore[union-attr]
        try:
            code, output = await self._execute(
                chat, answer, call, Command(command=line, cwd=folder, shown_cwd=shown, confinement=confinement),
                timeout=userhooks.TIMEOUT,
            )
        except asyncio.CancelledError:
            self._cut_short(chat, answer, call)
            raise
        said = userhooks.result(hook, line, code, output, about)
        bad = userhooks.failed(code)
        self._finish(chat, answer, call, "error" if bad else "done", said)
        return call, bad, said

    def _sandbox_result(self) -> sandbox.Probe:
        """Whether commands run in a sandbox here: probed at the first command, then kept
        (the probe starts bubblewrap once). Called off the event loop."""
        if self._sandbox_found is None:
            self._sandbox_found = self._probe_sandbox()
        return self._sandbox_found

    def _change_card(self, chat: Chat, change: Change) -> ChangeView:
        """What the card of a file change shows: the change, and why it is asked about when its
        folder would not ask (a file that runs code by itself, agent/guard.py)."""
        policy = self._policy_for(chat.id)
        asked = policy is not None and policy.asked_for_code(Path(change.path))
        return _view(change, (guard.RUNS_CODE,) if asked else ())

    @staticmethod
    def _sandbox_state(found: sandbox.Probe) -> dict[str, Any]:
        """What a card says about the sandbox its command runs in (CommandView's fields)."""
        return {"sandbox": "on" if found.program else "off", "sandbox_code": "" if found.note is None else found.note.code}

    async def _execute(
        self, chat: Chat, answer: Message, call: ToolCall, command: Command, timeout: float | None = None
    ) -> tuple[int | None, str]:
        """Run a command the user allowed (or set: a hook) on `call`'s card: its output shown
        live, stopped with the task. Returns its exit code (None: timed out) and output."""
        assert call.command is not None
        call.status = "running"
        call.command = call.command.model_copy(update={"status": "running"})
        self._publish_message(chat, answer)
        loop, started = asyncio.get_running_loop(), time.monotonic()

        def live(text: str) -> None:  # the runner's thread: the output so far
            loop.call_soon_threadsafe(self._live_output, chat, answer, call, text)

        stop = threading.Event()
        limit = {"timeout": timeout} if timeout is not None else {}
        job = asyncio.ensure_future(asyncio.to_thread(run_command, command, on_output=live, stop=stop, **limit))
        try:
            code, output = await asyncio.shield(job)
        except asyncio.CancelledError:  # the user pressed stop: the command is stopped too
            stop.set()
            update: dict = {"status": "stopped"}
            try:  # its last lines (the error the user stopped it for), once it is stopped
                update["output"] = (await asyncio.wait_for(job, STOP_WAIT))[1]
            except (TimeoutError, asyncio.CancelledError):
                pass  # the output shown so far stays
            update["seconds"] = round(time.monotonic() - started, 1)
            call.command = call.command.model_copy(update=update)
            raise
        status = "timeout" if code is None else "done"
        seconds = round(time.monotonic() - started, 1)
        call.command = call.command.model_copy(update={"status": status, "exit_code": code, "output": output, "seconds": seconds})
        return code, output

    async def _built(
        self, chat: Chat, result: CheckResult, changed: builtins.list[Path], touched: dict[Path, str | None]
    ) -> str:
        """After an app-led build that passed its check: its files count as the task's
        changes (to check and review), then the user's end hooks run.
        What still fails, or "": no model read the build's write hooks, so those that still
        fail (each command's last run: the file as it is now) are said too."""
        latest: dict[str, ToolCall] = {}
        for message in self._current(chat):
            for call in message.tool_calls:
                if call.name == userhooks.TOOL and call.detail.get("event") == "after_write":
                    latest[call.arguments] = call
        self._app_changes(chat, changed, touched)
        failures = [
            c.output for c in latest.values()
            if c.status == "error" and c.command is not None and c.command.exit_code is not None
        ]  # fmt: skip
        if touched:
            failures.append(await self._end_hooks(chat, result.answer, touched))
        return "\n\n".join(f for f in failures if f)

    def _hooks_failed(self, chat: Chat, answer: Message, failure: str, round_: int) -> str:
        """The user's end hooks failed: the task goes back to the model with what they said,
        at most MAX_END_ROUNDS times; then it must report (returns the stuck reason)."""
        if round_ <= userhooks.MAX_END_ROUNDS:
            self._add_note(chat, answer, Message(
                role="note", kind="hook", content=HOOK_END.format(failure=failure), detail={"round": str(round_)},
            ))  # fmt: skip
            return ""
        self._stuck(chat, "hook_failed", after=answer, failure=failure)
        return "hook_failed"

    async def _end_hooks(self, chat: Chat, answer: Message, touched: Iterable[Path]) -> str:
        """The user's `task_end` hooks for the folders the task changed; what failed, or ""."""
        failures = []
        for hook in userhooks.at_end(self._hooks(), touched):
            _, bad, said = await self._run_hook(chat, answer, hook, userhooks.command_line(hook), None)
            if bad:
                failures.append(said)
        return "\n\n".join(failures)

    async def _mcp_tools(self) -> dict[str, mcp.McpTool]:
        """The MCP tools a task starts with: of the servers that are ready (waiting a little
        for those starting), by the name the model calls; the first of two that would
        have the same name."""
        if self._mcp_hub is None or self._policy is None:
            return {}
        tools = await asyncio.to_thread(self._mcp_hub.tools)
        found: dict[str, mcp.McpTool] = {}
        for tool in tools:
            found.setdefault(tool.function, tool)
        return found

    async def _run_mcp(self, chat: Chat, answer: Message, call: ToolCall, tool: mcp.McpTool) -> None:
        """A call to an MCP server's tool: approved by the user (or allowed "always" for
        this tool), run, its result marked as information from a program."""
        assert self._mcp_hub is not None
        try:
            arguments = json.loads(call.arguments or "{}")
        except ValueError:
            arguments = None
        if not isinstance(arguments, dict):
            return self._finish(chat, answer, call, "error", "Error: the arguments must be a JSON object.")
        allowed = self._mcp_hub.allowed(tool)
        call.mcp = McpView(server=tool.server, tool=tool.name, allowed=allowed)
        if not allowed:
            decision = await self._ask(chat, answer, call)
            if decision == "reject":
                call.mcp = call.mcp.model_copy(update={"status": "rejected"})
                return self._finish(chat, answer, call, "rejected", _not_allowed("this call"))
            if decision == "rule":
                self._keep_mcp_tool(tool.server, tool.name)
                call.mcp = call.mcp.model_copy(update={"allowed": True})
        call.status = "running"
        call.mcp = call.mcp.model_copy(update={"status": "running"})
        self._publish_message(chat, answer)
        cancel = threading.Event()
        try:
            result = await asyncio.to_thread(self._mcp_hub.call, tool, arguments, cancel)
        except asyncio.CancelledError:
            cancel.set()  # the server is told the request is cancelled
            raise
        call.mcp = call.mcp.model_copy(update={"status": "error" if result.failed else "done"})
        return self._finish(chat, answer, call, "error" if result.failed else "done", result.text)

    def _cut_short(self, chat: Chat, answer: Message, call: ToolCall) -> None:
        """A call the task's stop cut short: the model and its card say who stopped it."""
        by = self._stopped_by.get(chat.id, "user")
        if by != "user":
            call.detail = {**call.detail, "stopped_by": by}
        self._finish(chat, answer, call, "rejected", STOPPED[by])

    async def _run_tool(self, chat: Chat, answer: Message, call: ToolCall) -> None:
        tool = self._mcp.get(chat.id, {}).get(call.name)
        if tool is not None:
            return await self._run_mcp(chat, answer, call, tool)
        if call.name.startswith(mcp.PREFIX):
            names = ", ".join(self._mcp.get(chat.id, {})) or "none"
            return self._finish(
                chat, answer, call, "error",
                f"Error: there is no tool {call.name} in this task. The MCP tools it has: {names}.",
            )  # fmt: skip
        while True:
            policy = self._policy_for(chat.id)
            assert policy is not None
            toolbox = Toolbox(policy, self.changes, chat.id)
            result = await asyncio.to_thread(toolbox.run, call.name, call.arguments)
            if result.access is None:
                break
            folder = result.access.folder
            call.access = AccessView(folder=policy.show(folder), allow_always=result.access.allow_always)
            decision = await self._ask(chat, answer, call)
            if decision == "reject":
                call.access = call.access.model_copy(update={"status": "denied"})
                return self._finish(chat, answer, call, "rejected", _not_allowed(f"access to {call.access.folder}"))
            self._granted.setdefault(chat.id, set()).add(folder)  # "always" covers this chat too
            if decision == "always" and result.access.allow_always:
                self._trust(folder)
                call.access = call.access.model_copy(update={"status": "always"})
            else:
                call.access = call.access.model_copy(update={"status": "once"})
            call.status = "running"
            self._publish_message(chat, answer)

        if result.change is not None:
            call.change = self._change_card(chat, result.change)
            if result.applied:
                call.approved = "folder"
                return self._finish(chat, answer, call, "done", result.output)
            if await self._ask(chat, answer, call) == "reject":
                self.changes.reject(result.change.id)
                call.change = self._change_card(chat, self.changes.get(result.change.id))
                return self._finish(chat, answer, call, "rejected", result.note + _not_allowed("this change"))
            try:
                applied = await asyncio.to_thread(self.changes.apply, result.change.id)
                call.change = self._change_card(chat, applied)
                said = result.note + applied_message(applied, self._policy_for(chat.id))
                return self._finish(chat, answer, call, "done", said)
            except ChangeError as exc:
                try:
                    call.change = self._change_card(chat, self.changes.get(result.change.id))
                except ChangeError:
                    pass  # the record is gone: the call keeps the change as it was shown
                return self._finish(chat, answer, call, "error", f"Error: {exc}")

        if result.command is not None:
            command = result.command
            original_command = command.command
            project_root = policy.base or policy.start or command.cwd
            chain = toolchains.detect(_listing(project_root))
            if chain is not None:
                command = replace(
                    command,
                    command=toolchains.local_command(command.command, project_root, chain, cwd=command.cwd),
                )
            # The sandbox the approved command runs in (agent/sandbox.py); shown on its card from
            # the first state, so the user sees what will run before deciding.
            found = await asyncio.to_thread(self._sandbox_result)
            command = replace(command, confinement=sandbox.confine(found, policy, command.cwd))
            call.command = CommandView(command=command.command, cwd=command.shown_cwd, **self._sandbox_state(found))
            rules = tuple(self._command_rules())
            verdict = await asyncio.to_thread(  # its patterns are expanded on disk
                permissions.judge, command.command, command.cwd, rules,
                home=policy.home, reachable=policy.reachable, encloses=policy.encloses,
            )  # fmt: skip
            if verdict.decision == "deny":
                call.command = call.command.model_copy(update={"status": "rejected", "rules": list(verdict.rules)})
                return self._finish(chat, answer, call, "rejected", RULE_DENIED.format(rule=verdict.rules[0]))
            # The guard: a risk in the words asks the user each time, whatever the rules allow, and
            # no rule is offered for it (a rule would not be kept for it: it would never run unasked).
            risks = guard.assess(command.command)
            if risks:
                verdict = permissions.Verdict("ask")
                call.command = call.command.model_copy(update={"risks": list(risks)})
            # The user's checks for the model's command, before it is asked about or run: a
            # failure refuses it (what the check said is what to fix). The app's own checks
            # are not gated: they only look at the work.
            hooked = () if call.app else self._hooks()
            for hook in userhooks.before_command(hooked, original_command, command.cwd, policy.home):
                _, bad, said = await self._run_hook(
                    chat, answer, hook, userhooks.command_line(hook), call, about=original_command, before=True
                )
                if bad:
                    call.command = call.command.model_copy(update={"status": "rejected"})
                    return self._finish(chat, answer, call, "rejected", HOOK_REFUSED.format(said=said))
            if verdict.decision == "allow":
                call.command = call.command.model_copy(update={"rules": list(verdict.rules)})
            else:
                scopes = [self._rule_scope(chat, place, policy) for place in verdict.places]
                offers = [
                    permissions.CommandRule(pattern=pattern, folder=str(scope) if scope else "")
                    for pattern, scope in zip(verdict.suggest, scopes, strict=True)
                    if permissions.pattern_error(pattern) is None
                ]
                call.command = call.command.model_copy(
                    update={
                        "suggest": [rule.pattern for rule in offers],
                        "scopes": [policy.show(Path(rule.folder)) if rule.folder else "" for rule in offers],
                    }
                )
                decision = await self._ask(chat, answer, call)
                if decision == "reject":
                    call.command = call.command.model_copy(update={"status": "rejected", "suggest": [], "scopes": []})
                    return self._finish(chat, answer, call, "rejected", _not_allowed("this command"))
                if decision == "rule" and offers:
                    self._keep_rules(offers)
                    call.command = call.command.model_copy(update={"rules": [rule.pattern for rule in offers]})
                call.command = call.command.model_copy(update={"suggest": [], "scopes": []})
            code, output = await self._execute(chat, answer, call, command)
            summary = "timed out and was stopped" if code is None else f"exit code {code}"
            if code is None and serving.names_address(output):
                summary += ". The server it started is not running any more: run_command ends all it started"
            environment = (
                f"Meitapo ran this in the project's {chain.bin.removesuffix('/bin')} environment.\n"
                if chain is not None and command.command != original_command else ""
            )
            return self._finish(
                chat, answer, call, "done" if code == 0 else "error", environment + f"[{summary}]\n{output}"
            )

        if result.web is not None:
            request = result.web
            call.web = WebView(kind=request.kind, target=request.target)
            if await self._ask(chat, answer, call) == "reject":
                call.web = call.web.model_copy(update={"status": "rejected"})
                what = "search" if request.kind == "search" else "page"
                return self._finish(chat, answer, call, "rejected", _not_allowed(f"this {what}"))
            call.status = "running"
            call.web = call.web.model_copy(update={"status": "running"})
            self._publish_message(chat, answer)
            try:
                with self._web_client() as client:
                    output = await asyncio.to_thread(
                        web.run, client, request, key=self._search_key(), language=_language_code(self._language)
                    )
            except web.WebError as exc:
                call.web = call.web.model_copy(update={"status": "error"})
                return self._finish(chat, answer, call, "error", f"Error: {exc}")
            call.web = call.web.model_copy(update={"status": "done"})
            return self._finish(chat, answer, call, "done", output)

        call.counts = result.counts
        self._finish(chat, answer, call, "error" if result.failed else "done", result.output)

    def _live_output(self, chat: Chat, answer: Message, call: ToolCall, text: str) -> None:
        """Show what a running command printed so far (not saved: the end result is). An
        update that comes after the end is dropped: it would replace the whole output."""
        if call.command is None or call.command.status != "running":
            return
        call.command = call.command.model_copy(update={"output": text})
        self._publish_message(chat, answer)

    # -- events ---------------------------------------------------------------------

    def _touch(self, chat: Chat) -> None:
        chat.updated = _now()
        self._save(chat)
        if chat.id not in self._deleted:  # the window would show it again
            self.bus.publish("chat", chat=chat.model_dump(mode="json"))

    def _publish_message(self, chat: Chat, message: Message) -> None:
        self.bus.publish("message", chat_id=chat.id, message=message.model_dump(mode="json"))


async def _entered(session: AbstractContextManager[Helper | None]) -> Helper | None:
    """Open a review session in a thread. A stop meanwhile (the user's, or the computer's
    sleep, or both) waits for it to open and closes it: left open, its reviewer would keep
    the GPU and the main model, which made way for it, would never run again."""
    entering = asyncio.ensure_future(asyncio.to_thread(session.__enter__))
    try:
        return await asyncio.shield(entering)
    except asyncio.CancelledError:
        with suppress(asyncio.CancelledError):
            await _settled(entering)
        if not entering.cancelled() and entering.exception() is None:
            try:
                await _closed(session)
            except asyncio.CancelledError:
                pass  # the stop is raised below
            except Exception as exc:  # the runtime says what this means for the model
                log.warning("the review session did not close: %s", exc)
        raise


async def _closed(session: AbstractContextManager[Helper | None]) -> None:
    """Close a review session in a thread, waited for through any stop of the task (the
    stop is raised after it); its failure is raised."""
    closing = asyncio.ensure_future(asyncio.to_thread(session.__exit__, None, None, None))
    await _settled(closing)
    closing.result()


async def _settled(future: asyncio.Future[Any]) -> None:
    """Until `future` is done, through any stop of the task awaiting it; a stop meanwhile
    is raised after (never lost)."""
    stopped = False
    while not future.done():
        try:
            await asyncio.shield(future)
        except asyncio.CancelledError:
            stopped = True  # it still ends, and is waited for
        except Exception:
            break  # it failed: the caller reads its result
    if stopped:
        raise asyncio.CancelledError


def _outcome(chat: Chat, task: Task) -> str:
    """How a finished task ended, from what it left in the chat."""
    start = next((i for i, m in enumerate(chat.messages) if m.id == task.message_id), None)
    after = chat.messages[start + 1 :] if start is not None else []
    last = next((m for m in reversed(after) if m.role == "assistant"), None)
    if last is None or last.status == "error":
        return "error"
    if last.status == "stopped" and not last.repeat:
        return "stopped"
    if last.kind == "question":
        return "asked"
    reasons = [m.detail.get("reason") for m in after if m.role == "note" and m.kind == "stuck"]
    if "review_failed" in reasons[-1:]:
        return "rejected"  # the words say what the supervisor still finds
    if "check_failed" in reasons:
        return "reported"  # the words say a check still fails
    return "answered"


def _inside(folder: str, path: str) -> str:
    """A path the model gave, relative to the project folder unless it is absolute."""
    return path if path.startswith(("/", "~")) else f"{folder.rstrip('/')}/{path}"


def _listing(root: Path) -> list[str]:
    """The project's files two levels deep, relative to it: enough to tell its toolchain."""
    try:
        return [p.relative_to(root).as_posix() for p in [*root.glob("*"), *root.glob("*/*")] if p.is_file()][:500]
    except OSError:
        return []


_KNOWN_TOOLS = {spec["function"]["name"] for spec in TOOL_SPECS} | CONTROL_TOOLS | {taskplan.TOOL}
_RUNS = ("run_command:", "trial_run:")  # repeat keys of calls that run the code
_TOOL_WORD = re.compile(r"(?<![\w-])(" + "|".join(sorted(n for n in _KNOWN_TOOLS if "_" in n)) + r")(?![\w-])")


def _known_tool(name: str) -> bool:
    """One of Meitapo's tools, or an MCP server's (whether the task has it is said when run)."""
    return name in _KNOWN_TOOLS or name.startswith(mcp.PREFIX)

_THINK_TAG = re.compile(r"<think>.*?</think>|</?think>", re.DOTALL)
# A tool call written as text, in the formats models use. Hermes/Qwen: <tool_call>{json}
# </tool_call>; Gemma 4: <|tool_call>call:NAME{key:<|"|>text<|"|>}<tool_call|>; and bare
# JSON {"name": ..., "arguments": ...} (Qwen3 1.7B, when the server did not take it as a call).
_TOOL_TEXT = re.compile(r"<tool_call>\s*(.*?)\s*(?:</tool_call>|\Z)", re.DOTALL)
_GEMMA_CALL = re.compile(r"<\|tool_call>\s*call:([\w-]+)\s*(.*?)\s*(?:<tool_call\|>|\Z)", re.DOTALL)
_GEMMA_STRING = re.compile(r'<\|"\|>(.*?)<\|"\|>', re.DOTALL)
_JSON_CALL_START = re.compile(r'\{\s*"name"\s*:')
# A tag named after a tool, in any case, `-` or `_`: <list_dir>~/x</list_dir>, <List_dir>
# /home/u </List_dir> or <List_dir> alone (Qwen3 1.7B, as its whole answer), <read_file
# path="a.py"/>. Unclosed, it is a call only alone on its line, or as the step's only line
# (cut before its closing tag); in prose it names a tool. `answer` is left to _ANSWER_TAG.
_TAG_OPEN = re.compile(r"<([A-Za-z][\w-]*)((?:\s+[\w-]+\s*=\s*(?:\"[^\"]*\"|'[^']*'))*)\s*(/?)>")
# A tag shown as code is no call (unless it is the whole step): fences, inline code of any
# number of backticks, an indented block after a blank line.
_CODE = re.compile(
    r"```.*?(?:```|\Z)|~~~.*?(?:~~~|\Z)|(`+)[^\n]*?(?<!`)\1(?!`)|(?:\A|\n[ \t]*\n)(?:(?: {4}|\t)[^\n]*(?:\n|\Z))+",
    re.DOTALL,
)
_TAG_ATTRIBUTE = re.compile(r"([\w-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")
_PARAMETERS = {spec["function"]["name"]: spec["function"]["parameters"] for spec in STEP_SPECS}
# Keys whose text is what a call written as text meant to say to the user.
_SPOKEN_KEYS = ("text", "answer", "message", "content", "_content", "question")
# The app's turn, written by the model as if it were the app (a tool result it imagines):
# everything from there on is invented.
_INVENTED_TURN = re.compile(r"<tool_response>|<\|im_start\|>|<\|start_header_id\|>|<start_of_turn>", re.DOTALL)
_ANSWER_TAG = re.compile(r"<answer>\s*(.*?)\s*(?:</answer>|\Z)", re.DOTALL)
# A control tool's name alone on a line: the call it meant, written as text (Qwen3 1.7B
# began its words with "answer" when only words were allowed).
_TOOL_NAME_LINE = re.compile(r"^[ \t]*(?:" + "|".join(sorted(CONTROL_TOOLS)) + r")[ \t]*$\n?", re.MULTILINE)
# The app's own reminder at the end of each user message, said back as if it were the
# answer ("Відповідай українською. Я швидко відповідаю...").
_REMINDER_ECHO = re.compile(
    r"^[ \t]*\(?(?:" + "|".join(re.escape(r.strip("()")) for r in LANGUAGE_REMINDERS.values())
    + r"|Reply in [A-Z][a-z]+\.)\)?[ \t]*",
    re.MULTILINE,
)


def _clean(text: str) -> str:
    """Words without the markup models leak into them: <think> tags (even with thinking
    off); a tool call written as text (`_written_calls`): when it is all there is, what it
    meant to say is kept (an answer's text, a question), otherwise it is dropped; an
    <answer> tag's text, which is the answer; a tool result the model imagines (from the
    app's turn marker on); a control tool's name alone on a line; the app's language
    reminder, said back."""
    text = _THINK_TAG.sub("", text)
    invented = _INVENTED_TURN.search(text)
    if invented:
        text = text[: invented.start()]
    calls = _written_calls(text)
    # What is around the calls (a full stop right after one went with it).
    ends = [b + (text[b : b + 1] in (".", ",")) for _, b, _, _ in calls]
    outside = "".join(text[a:b] for a, b in zip([0, *ends], [*(c[0] for c in calls), len(text)], strict=True))
    if calls:
        if outside.strip():
            text = outside
        else:
            text = "\n\n".join(_spoken(args) for _, _, name, args in calls if _spoken(args))
    tagged = _ANSWER_TAG.search(text)
    if tagged and tagged.group(1).strip():
        text = tagged.group(1)
    return _REMINDER_ECHO.sub("", _TOOL_NAME_LINE.sub("", text)).strip()


def _written_calls(text: str) -> list[tuple[int, int, str, dict]]:
    """Tool calls written as text: (start, end, name, arguments), in order. Bare JSON
    counts only with the name of one of Meitapo's tools (a user may ask for JSON)."""
    found: list[tuple[int, int, str, dict]] = []
    for match in _TOOL_TEXT.finditer(text):
        call = _json_call(match.group(1))
        found.append((match.start(), match.end(), *(call or ("", {}))))
    for match in _GEMMA_CALL.finditer(text):
        found.append((match.start(), match.end(), match.group(1), _gemma_arguments(match.group(2))))
    taken = [(a, b) for a, b, _, _ in found]
    for start, end, name, arguments in _tag_calls(text):
        if not any(a < end and start < b for a, b in taken):
            found.append((start, end, name, arguments))
            taken.append((start, end))
    decoder = json.JSONDecoder()
    for match in _JSON_CALL_START.finditer(text):
        if any(a <= match.start() < b for a, b in taken):
            continue
        try:
            value, end = decoder.raw_decode(text, match.start())
        except ValueError:
            continue
        call = _json_call(value)
        if call is not None and _known_tool(call[0]) and not any(a < end and match.start() < b for a, b in taken):
            found.append((match.start(), end, *call))
            taken.append((match.start(), end))
    return sorted(found)


def _tag_calls(text: str) -> list[tuple[int, int, str, dict]]:
    """Tool calls written as tags named after a tool (_TAG_OPEN): (start, end, name,
    arguments). The arguments: the tag's attributes, then what is inside it: a JSON
    object, or the one required argument still missing. A tag whose inside fits no
    argument is left as text (making the call would drop what it says)."""
    found: list[tuple[int, int, str, dict]] = []
    code = [m.span() for m in _CODE.finditer(text)]
    position = 0
    while (opening := _TAG_OPEN.search(text, position)) is not None:
        start, position = opening.start(), opening.end()
        name = str(opening.group(1)).lower().replace("-", "_")
        if name == "answer" or name not in _KNOWN_TOOLS:
            continue
        arguments: dict = {m.group(1): m.group(2) if m.group(2) is not None else m.group(3) for m in _TAG_ATTRIBUTE.finditer(opening.group(2))}
        end, body = opening.end(), ""
        if not opening.group(3):  # not <name/>: what is inside, up to </name> before the next <name>
            spelled = "".join("[-_]" if c in "-_" else re.escape(c) for c in name)
            following = re.compile(rf"<{spelled}[\s/>]", re.IGNORECASE).search(text, opening.end())
            limit = following.start() if following else len(text)
            closing = re.compile(rf"</{spelled}\s*>", re.IGNORECASE).search(text, opening.end(), limit)
            if closing is not None:
                body, end = text[opening.end() : closing.start()].strip(), closing.end()
            else:  # unclosed: alone on its line, or the step's only line (its argument after it)
                line_start = text.rfind("\n", 0, start) + 1
                line_end = len(text) if (n := text.find("\n", end)) < 0 else n
                if text[line_start:start].strip():
                    continue  # in prose: it names a tool
                if text[end:line_end].strip():
                    if text[:line_start].strip() or text[line_end:].strip():
                        continue
                    body, end = text[end:line_end].strip(), line_end
        whole = not text[:start].strip() and not text[end:].strip()
        if any(a <= start < b for a, b in code) and not whole:
            continue
        if body:
            fitted = _tag_arguments(name, arguments, body)
            if fitted is None:
                position = end  # left as text, with what is inside it
                continue
            arguments = fitted
        found.append((start, end, name, arguments))
        position = end
    return found


def _tag_arguments(name: str, arguments: dict, body: str) -> dict | None:
    """A tag's arguments with what is inside it: a JSON object's, or the first required
    argument still missing (every one given: the inside is extra). None when it fits no
    argument."""
    try:
        value = json.loads(body)
    except ValueError:
        value = body
    if isinstance(value, dict):
        return arguments | (value["arguments"] if isinstance(value.get("arguments"), dict) else value)
    parameters = _PARAMETERS.get(name, {})
    missing = [key for key in parameters.get("required", []) if key not in arguments]
    if not missing:
        return arguments
    kind = parameters["properties"][missing[0]].get("type")
    if kind == "string":
        return arguments | {missing[0]: value if isinstance(value, str) else body}
    if kind == "array" and isinstance(value, list):
        return arguments | {missing[0]: value}
    return None


def _known_facts(root: Path, output: str) -> str:
    """What the code defines that a failure's output names, after the project's outline."""
    return facts.outline(root) + facts.definitions(output, root)


def _json_call(value: str | object) -> tuple[str, dict] | None:
    if isinstance(value, str):
        try:
            value = json.JSONDecoder().raw_decode(value.strip())[0]
        except ValueError:
            return None
    if not isinstance(value, dict) or not isinstance(value.get("name"), str):
        return None
    arguments = value.get("arguments", value.get("parameters", {}))
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            arguments = {}
    return value["name"], arguments if isinstance(arguments, dict) else {}


def _gemma_arguments(body: str) -> dict:
    """Gemma 4's arguments, `{key:<|"|>text<|"|>,n:3}`, as a dict ({} if unreadable)."""
    strings: list[str] = []

    def hold(match: re.Match[str]) -> str:
        strings.append(match.group(1))
        return json.dumps(f"\x00{len(strings) - 1}")

    shaped = re.sub(r"([{,]\s*)([A-Za-z_][\w-]*)\s*:", r'\1"\2":', _GEMMA_STRING.sub(hold, body.strip() or "{}"))
    try:
        value = json.loads(shaped)
    except ValueError:
        return {}

    def back(item: object) -> object:
        if isinstance(item, str) and item.startswith("\x00") and item[1:].isdigit():
            return strings[int(item[1:])]
        if isinstance(item, dict):
            return {k: back(v) for k, v in item.items()}
        if isinstance(item, list):
            return [back(v) for v in item]
        return item

    value = back(value)
    return value if isinstance(value, dict) else {}


def _spoken(arguments: dict) -> str:
    return next((arguments[k].strip() for k in _SPOKEN_KEYS if isinstance(arguments.get(k), str)), "")


def _leaked_call(text: str) -> tuple[str, dict] | None:
    """A step that is only a tool call written as text (the server did not parse it): the
    call it is, so it is made. Not `answer`: its text is the answer (`_clean`)."""
    text = _THINK_TAG.sub("", text)
    calls = _written_calls(text)
    if len(calls) != 1:
        return None
    start, end, name, arguments = calls[0]
    if (text[:start] + text[end:]).strip() or name == "answer" or not _known_tool(name):
        return None
    return name, arguments



def _tail(text: str, lines: int) -> str:
    return "\n".join((text or "").strip().splitlines()[-lines:])


def _diagnosis_files(root: Path, written: dict[str, str], output: str, command: str) -> dict[str, str]:
    """What the model sees when diagnosing, as it is on disk now, the most telling first (only the first may
    fit): the files the failure names, the last named first; the ones the command names (`app.main:app` is
    app/main.py); those this task wrote; then the other code files (a failing test names only itself, while
    the bug is in the code it tests)."""
    code = [path.relative_to(root).as_posix() for path in facts.code_files(root)]
    named = {relative: _named_at(output, relative, root) for relative in code}
    entries = [r for r in code if _named_at(command, r, root) >= 0 or (r.endswith(".py") and _module_in(command, r))]
    paths = sorted((r for r in code if named[r] >= 0), key=lambda r: -named[r]) + entries + list(written) + code
    files = {}
    for relative in list(dict.fromkeys(paths))[:8]:
        text = _read_text(root / relative) if not relative.startswith(("/", "~")) else None
        if text is not None or relative in written:
            files[relative] = text if text is not None else written[relative]
    return files


def _named_at(text: str, relative: str, root: PurePath) -> int:
    """Where `text` last names the project's file, or -1: by its whole path, by its path in the project, or by
    the end of that path (from a folder of the project, or the bare name), never as the end of another file's
    path (a library's `middleware/base.py` is not the project's `repositories/base.py`)."""
    text = text.replace("\\", "/")  # a Windows traceback's
    parts = relative.split("/")
    alone = r"(?<![\w./-])(?:\./)?"
    ends = (alone + re.escape("/".join(parts[n:])) for n in range(len(parts)))
    patterns = (re.escape(f"{root.as_posix()}/{relative}"), *ends)
    return max((found.start() for p in patterns for found in re.finditer(p + r"(?![\w-])", text)), default=-1)


def _module_in(command: str, relative: str) -> bool:
    """A Python file the command names as a module: `app.main:app`, `-m tools.serve`."""
    module = re.escape(relative.removesuffix(".py").replace("/", "."))
    return re.search(rf"(?<![\w./-]){module}(?![\w./-])", command) is not None


def _served_before(chat: Chat, command: str) -> bool:
    """A trial in this chat found a server by running this command."""
    return any(
        call.name == "trial_run" and call.command is not None and call.command.command == command
        and call.command.output.startswith("Served at")
        for message in chat.messages for call in message.tool_calls
    )  # fmt: skip


def _failed(call: ToolCall) -> bool:
    """The command ran and exited with an error (not rejected, not timed out)."""
    return call.status == "error" and call.command is not None and call.command.status == "done"


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _language_code(language: str | None) -> str:
    """"Ukrainian" -> "uk" (for Wikipedia in the user's language); English otherwise."""
    return next((code for code, name in LANGUAGES.items() if name == language), "en")


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def _parses(arguments: str) -> bool:
    try:
        json.loads(arguments or "{}")
    except ValueError:
        return False
    return True


def _too_long(status: int, body: str) -> bool:
    """The model's server refused the prompt as longer than its context (llama.cpp's
    `exceed_context_size_error`)."""
    return status == 400 and ("exceed_context_size" in body or "exceeds the available context size" in body)


def _clip(text: str, limit: int) -> str:
    """At most `limit` characters of a tool's result, marked when cut."""
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "\n[...]"


def _normalized(arguments: str) -> str:
    """A call's arguments in one spelling, to spot the same call made twice."""
    try:
        return json.dumps(json.loads(arguments or "{}"), sort_keys=True, ensure_ascii=False)
    except ValueError:
        return arguments.strip()


def _changed_check(located: Path | None, root: Path, content: str, checks: dict[str, list[str]]) -> str | None:
    """The failed check line that new content for a file drops, or None."""
    if located is None or not checks:
        return None
    try:
        relative = located.resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        return None
    return guided.changed_check(relative, content, checks)


def _edit_texts(call: ToolCall) -> tuple[str, str]:
    """An edit_file call's old_text and new_text."""
    try:
        args = json.loads(call.arguments or "{}")
    except ValueError:
        return "", ""
    if not isinstance(args, dict):
        return "", ""
    return str(args.get("old_text") or ""), str(args.get("new_text") or "")


def _edited_content(located: Path, call: ToolCall) -> str | None:
    """What write_file or edit_file would leave in the file, or None (not a file edit,
    or an edit the tool itself will refuse)."""
    try:
        args = json.loads(call.arguments or "{}")
    except ValueError:
        return None
    if not isinstance(args, dict):
        return None
    if call.name == "write_file":
        return str(args.get("content") or "")
    if call.name == "edit_file":
        current = _read_text(located)
        old, new = str(args.get("old_text") or ""), str(args.get("new_text") or "")
        if current is None or not old:
            return None
        edited = guided.apply_edit(current, old, new)
        # A text in several places is refused by the edit tool, but each place it is in would
        # change: a failed check's line among them is still a check edit (Qwen3 1.7B repeated
        # such an edit of its check, and was never told that is what it was doing).
        if edited is None and current.count(old) > 1:
            return current.replace(old, new)
        return edited
    return None


def _call_path(call: ToolCall) -> str:
    try:
        args = json.loads(call.arguments or "{}")
    except ValueError:
        return ""
    return str(args.get("path") or "") if isinstance(args, dict) else ""


def _build_request(request: str, call: ToolCall) -> str:
    """What build_project should build: the model's summary, with the user's words."""
    try:
        brief = str((json.loads(call.arguments or "{}") or {}).get("request") or "").strip()
    except (ValueError, AttributeError):
        brief = ""
    return f"{request}\n\n{brief}" if brief and brief not in request else request


def _manifests() -> set[str]:
    return {chain.manifest for chain in toolchains.toolchains() if chain.manifest} | {"pyproject.toml"}


def _build_failure(exc: Exception, answer: Message) -> str:
    """Why the app's build failed and what it left on disk, for the note that ends it."""
    written = [_call_path(c) for c in answer.tool_calls if c.name == "write_file" and c.status == "done"]
    left = f"Files written: {', '.join(p for p in written if p)}." if written else "No file was written."
    return f"The app could not build the project: {exc}. {left} Nothing was run."


def _project_root(path: Path, home: Path) -> Path | None:
    """The project a file belongs to: the nearest folder above it (below home) with a
    dependency manifest or a .git."""
    markers = _manifests() | {".git"}
    for folder in path.parents:
        if folder == home or folder == folder.parent:
            return None
        if any((folder / marker).exists() for marker in markers):
            return folder
    return None


# A tool's name said again and again in words while no call is made: the model tells of
# calls and their results instead of making them (Gemma 4 12B: "Виконую `edit_file`.
# Помилка." over and over, 4480 characters, nothing ran). Naming each tool once, as an
# answer about what Meitapo can do does, is no such thing. `answer` is a plain word.
# Judged when the reply has ended with no call (a preface may name the calls that follow
# it); cut while it streams only far past that, so a long one is not written to the end.
NARRATED_NAMES = 4
NARRATED_CUT = 10


def _narrating(text: str, times: int = NARRATED_NAMES) -> int | None:
    """Where words start telling of calls they do not make (the line where a tool said
    `times` times outside code was first named), or None."""
    seen: dict[str, list[int]] = {}
    code = [m.span() for m in _CODE.finditer(text)]
    for match in _TOOL_WORD.finditer(text):
        if any(a <= match.start() < b for a, b in code):
            continue
        starts = seen.setdefault(match.group(1), [])
        starts.append(match.start())
        if len(starts) >= times:
            return text.rfind("\n", 0, starts[0]) + 1
    return None


def _looping(text: str) -> int | None:
    """Where an answer starts saying the same again: its newest finished sentences
    (`_newest`) were already said in it; None if they were not. Checked as each
    sentence ends, so a loop is cut on its first repeat."""
    newest = _newest(text)
    if newest is None:
        return None
    start, window = newest
    return start if text.find(window) < start else None


def _grew_past(text: str, piece: str) -> bool:
    """Whether the piece just added took `text` past a multiple of LOOP_EVERY characters
    (so a long stream is checked now and then, not at every piece)."""
    return len(text) // LOOP_EVERY != (len(text) - len(piece)) // LOOP_EVERY


_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+|\n+")


def _copied(text: str, earlier: list[str]) -> bool:
    """Whether the newest finished sentences (`_newest`) are word for word in an earlier
    answer (`earlier`: whitespace-flattened)."""
    newest = _newest(text)
    if newest is None:
        return False
    flat = " ".join(newest[1].split())
    return any(flat in e for e in earlier)


def _newest(text: str) -> tuple[int, str] | None:
    """The newest finished sentences of a growing text, as few as make COPIED_SENTENCE
    characters (short sentences loop too), and where they start; None if not enough
    is finished yet. The last piece is left out: it may still be growing."""
    ends = [m.start() for m in _SENTENCE_END.finditer(text)]
    if not ends:
        return None
    end = ends[-1]
    for start in [0, *[m.end() for m in _SENTENCE_END.finditer(text)]][len(ends) - 1 :: -1]:
        window = text[start:end].strip()
        if len(window) >= COPIED_SENTENCE:
            return start + (len(text[start:end]) - len(text[start:end].lstrip())), window
    return None


def _probe(text: str) -> str:
    """The start of a text, whitespace-insensitive; "" while shorter than the probe."""
    flat = " ".join(text.split())
    return flat[:REPEAT_PROBE] if len(flat) >= REPEAT_PROBE else ""


def _stats(timings: dict) -> Stats:
    prompt = int(timings.get("prompt_n") or 0)
    cached = int(timings.get("cache_n") or 0)
    generated = int(timings.get("predicted_n") or 0)
    return Stats(
        prompt_tokens=prompt,
        cached_tokens=cached,
        generated_tokens=generated,
        prefill_tps=timings.get("prompt_per_second") if prompt else None,
        decode_tps=timings.get("predicted_per_second") if generated else None,
        context_used=prompt + cached + generated,
    )
