"""The values of a chat: its messages, tool calls and views, and the errors the loop raises and catches."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from meitapo.agent import sandbox
from meitapo.agent.changes import ChangeView
from meitapo.app import titles as _titles
from meitapo.app.chat.notes import TITLE_LENGTH
from meitapo.errors import Refusal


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
    settings: str = ""  # the settings the failing code reads, with the project's sample values (agent/facts.py)
    unfinished: bool = False  # a step was still at work when its time was up: neither a pass nor a failure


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


@dataclass(frozen=True)
class PreviewTarget:
    """What the preview of a project needs (decision 101): where it is and the sandbox its command runs in."""

    title: str
    folder: Path
    shown: str  # how the user knows the folder (~/shop)
    confinement: sandbox.Confinement | None
    sandbox_code: str  # why there is no sandbox, when there is none
    worked: str = ""  # the start command that served the project before
