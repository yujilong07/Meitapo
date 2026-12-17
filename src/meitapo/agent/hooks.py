"""Hooks: commands the user sets to run at a point of the model's work, without asking.

As Claude Code's hooks, for the checks a project needs every time:

- `after_write`: after the model writes a file the hook's pattern matches (`*.py`,
  `src/*.ts`), e.g. `ruff check {file}`. A failure goes to the model with the write's
  result; the file stays written.
- `before_command`: before a command its pattern names, wherever in the line (`git
  commit *` also in `git add . && git commit -m x`, read as a deny rule reads it), e.g.
  `pytest -q`. A failure refuses the command, with the output.
- `task_end`: when the model says a task that changed files is done, e.g. `npm test`.
  A failure sends the task back with the output, a few rounds at most.

Only the user makes hooks: they live in the settings, which the model can never reach
(as command rules, decision 44): a hook in the project's own files would let the model,
or a cloned repository, run anything. Each hook counts in one folder (its project), runs
there, and is shown in the task as a step of the app's.

Pure: which hooks fit, the command line, what the model is told; app/chat/execution.py runs them.
"""

from __future__ import annotations

import fnmatch
import os
import shlex
from collections.abc import Iterable, Sequence
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict

from meitapo.agent import permissions

Event = Literal["after_write", "before_command", "task_end"]
EVENTS: tuple[Event, ...] = ("after_write", "before_command", "task_end")
TOOL = "hook"  # how a hook's run shows in the task: a step the app made
TIMEOUT = 300  # seconds: a test suite may take a while
COMMAND_CHARS = 1000
MATCH_CHARS = 200
OUTPUT_LINES = 40  # of a failure, for the model
MAX_END_ROUNDS = 3  # times task_end hooks send a task back; then it reports
FILE = "{file}"
# cmd expands these even inside double quotes: a file name holding one is not passed.
CMD_EXPANDS = ("%", "!")


class Hook(BaseModel):
    """One hook, as the settings keep it (read one by one, leniently: settings.py)."""

    model_config = ConfigDict(frozen=True, extra="forbid")  # a field it does not know: not run

    event: Event
    command: str
    folder: str  # absolute: where it counts and runs
    match: str = ""  # after_write: a file pattern; before_command: a command pattern


def hook_error(hook: Hook) -> str | None:
    """Why this cannot be a hook, or None. (A stable word: the API sends `hook.<it>`.)"""
    command = hook.command.strip()
    if not command:
        return "empty_command"
    if len(command) > COMMAND_CHARS or len(hook.match) > MATCH_CHARS:
        return "too_long"
    if not hook.folder or not Path(hook.folder).is_absolute():
        return "bad_folder"
    if FILE in command and hook.event != "after_write":
        return "file_needs_write"
    if not _file_unquoted(command):
        return "file_in_quotes"
    if hook.event == "after_write" and not hook.match.strip():
        return "needs_match"
    if hook.event == "before_command" and permissions.pattern_error(hook.match) is not None:
        return "bad_pattern"
    return None


def after_write(hooks: Sequence[Hook], path: Path) -> list[Hook]:
    """The `after_write` hooks for a file written at `path`: in their folder, the pattern
    matching its path from there (`src/*.py`) or, without a slash, its name (`*.py`)."""
    out = []
    for hook in _usable(hooks):
        if hook.event != "after_write" or not _inside(path, hook.folder):
            continue
        relative = PurePosixPath(path.relative_to(hook.folder).as_posix())
        pattern = hook.match.strip()
        target = relative.as_posix() if "/" in pattern else relative.name
        if fnmatch.fnmatchcase(target, pattern):
            out.append(hook)
    return out


def before_command(hooks: Sequence[Hook], command: str, cwd: Path, home: Path) -> list[Hook]:
    """The `before_command` hooks a command run in `cwd` sets off: it holds the pattern's
    command anywhere in the line, however written, in the hook's folder or one a `cd` of
    the line leads to (as a deny rule for that folder matches)."""
    return [
        hook
        for hook in _usable(hooks)
        if hook.event == "before_command" and permissions.holds(command, cwd, hook.match, home, hook.folder)
    ]


def at_end(hooks: Sequence[Hook], changed: Iterable[Path]) -> list[Hook]:
    """The `task_end` hooks of the folders the task changed files in."""
    paths = list(changed)
    return [h for h in _usable(hooks) if h.event == "task_end" and any(_inside(p, h.folder) for p in paths)]


def command_line(hook: Hook, file: Path | None = None, posix: bool = os.name == "posix") -> str | None:
    """The hook's command, `{file}` replaced by the written file, quoted for the shell the
    runner uses (bash; cmd on Windows), so a name the model chose stays one argument and
    never adds code. None: the name cannot be passed so (cmd expands `%` and `!` even in
    quotes; Windows names cannot hold `"`)."""
    if file is None:
        return hook.command
    name = str(file)
    if posix:
        quoted = shlex.quote(name)
    elif any(c in name for c in CMD_EXPANDS):
        return None
    else:
        quoted = f'"{name}"'  # cmd reads & | < > ^ inside double quotes as text
    return _unwrapped(hook.command).replace(FILE, quoted)


def with_hook(hooks: Sequence[Hook], new: Hook) -> tuple[Hook, ...]:
    """The hooks with `new` added; the same one again is kept once."""
    return tuple(h for h in hooks if h != new) + (new,)


def without_hook(hooks: Sequence[Hook], gone: Hook) -> tuple[Hook, ...]:
    return tuple(h for h in hooks if h != gone)


def result(hook: Hook, command: str, code: int | None, output: str, about: str = "") -> str:
    """What the model is told: facts (the user's check, what it said) and what to do."""
    what = {
        "after_write": f"after writing {about}",
        "before_command": "before this command",
        "task_end": "at the end of the task",
    }[hook.event]
    if code == 0:
        return f"The user's check `{command}` ({what}) passed."
    status = "did not finish in time" if code is None else f"failed (exit code {code})"
    tail = "\n".join(output.strip().splitlines()[-OUTPUT_LINES:])
    return f"The user's check `{command}` ({what}) {status}:\n{tail}"


def failed(code: int | None) -> bool:
    return code != 0


def _usable(hooks: Sequence[Hook]) -> list[Hook]:
    """Only hooks that pass the checks run (the settings file may be edited by hand)."""
    return [hook for hook in hooks if hook_error(hook) is None]


def _unwrapped(command: str) -> str:
    """`"{file}"` and `'{file}'` as `{file}`: the path is quoted when it is put in."""
    return command.replace(f'"{FILE}"', FILE).replace(f"'{FILE}'", FILE)


def _file_unquoted(command: str) -> bool:
    """Every `{file}` is outside quotes (or quoted whole on its own): inside a quoted string
    the path's own quoting would be text, and the shell would read what the name holds."""
    text, quote, i = _unwrapped(command), "", 0
    while i < len(text):
        if text.startswith(FILE, i):
            if quote:
                return False
            i += len(FILE)
            continue
        ch = text[i]
        if quote:
            if ch == quote:
                quote = ""
            elif ch == "\\" and quote == '"':
                i += 1
        elif ch in "'\"":
            quote = ch
        elif ch == "\\":
            i += 1
        i += 1
    return True


def _inside(path: Path, folder: str) -> bool:
    base = Path(folder)
    return path == base or base in path.parents
