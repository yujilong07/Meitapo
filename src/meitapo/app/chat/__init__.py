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

The package (decision 126): `service.py` is `ChatService`, the chats and the queue of tasks; the loop's
pieces are in the modules beside it, each a group of its methods that the class takes back by name:
`turn` (one turn), `steps` (look, outline, contract, repair, handoff), `stream` (the request and the streamed
answer), `checks` (the guided check, the debug loop, the trial), `execution` (the tools the model called),
`review` (supervisor and reviewer rounds), `access` (where a task may read and write), `projects`
(projects, features, previews, issues, pull requests). `models` holds the values, `notes` what the app says to the
model and the loop's limits, `shaping` the history sent to the model, `calls` the tool calls written as text,
`support` small helpers. The names the rest of the code imports from `meitapo.app.chat` are re-exported here.
"""

from __future__ import annotations

from meitapo.app.chat.calls import _written_calls
from meitapo.app.chat.models import (
    AccessView,
    Chat,
    ChatError,
    CommandView,
    Decision,
    McpView,
    Message,
    PreviewTarget,
    Stats,
    ToolCall,
    WebView,
    title_of,
)
from meitapo.app.chat.notes import (
    ANNOUNCED,
    AUTO_RESUMES,
    CUT_CALL,
    CUT_ROOM,
    GUIDANCE_NOTE,
    HANDOFF_REASONS,
    INTERRUPTED_RUNNING,
    LOOP_CALL,
    MAX_FAILURES,
    MAX_REPEATS,
    MAX_STEP_CALLS,
    NAME_ASK,
    NO_STEPS,
    PLAN_IDLE,
    PLAN_NEXT,
    PLAN_REPORTS,
    PUSHES,
    REPEATED,
    SHORTENED,
    STOPPED,
    STUCK_REASONS,
    TITLE_LENGTH,
    WORDS_MAX_TOKENS,
    _not_allowed,
)
from meitapo.app.chat.shaping import history
from meitapo.app.chat.support import (
    _closed,
    _diagnosis_files,
    _with_sample,
    _entered,
    _named_at,
    _outcome,
    _project_root,
    _read_text,
)
from meitapo.app.chat.service import ChatService

__all__ = [
    "ANNOUNCED",
    "AUTO_RESUMES",
    "CUT_CALL",
    "CUT_ROOM",
    "GUIDANCE_NOTE",
    "HANDOFF_REASONS",
    "INTERRUPTED_RUNNING",
    "LOOP_CALL",
    "MAX_FAILURES",
    "MAX_REPEATS",
    "MAX_STEP_CALLS",
    "NAME_ASK",
    "NO_STEPS",
    "PLAN_IDLE",
    "PLAN_NEXT",
    "PLAN_REPORTS",
    "PUSHES",
    "REPEATED",
    "SHORTENED",
    "STOPPED",
    "STUCK_REASONS",
    "TITLE_LENGTH",
    "WORDS_MAX_TOKENS",
    "AccessView",
    "Chat",
    "ChatError",
    "ChatService",
    "CommandView",
    "Decision",
    "McpView",
    "Message",
    "PreviewTarget",
    "Stats",
    "ToolCall",
    "WebView",
    "_closed",
    "_diagnosis_files",
    "_entered",
    "_named_at",
    "_not_allowed",
    "_outcome",
    "_project_root",
    "_read_text",
    "_with_sample",
    "_written_calls",
    "history",
    "title_of",
]
