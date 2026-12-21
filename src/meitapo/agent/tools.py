"""Tools the model can call: files anywhere the policy allows, and commands.

A tool either answers at once, or says what it needs from the user first:
    AccessNeeded   reading a folder that is not trusted yet
    a Change       writing a file (a diff to approve)
    a Command      running a shell command
Results are plain text, kept short: a slow CPU reads ~15 tokens a second,
so a whole large file in the context would cost minutes.
"""

from __future__ import annotations

import difflib
import fnmatch
import io
import json
import os
import platform
import re
from collections import Counter
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from meitapo import redact, tomodel
from meitapo.agent import codecheck, escapes, facts, plan, sandbox, web
from meitapo.agent.changes import Change, ChangeError, ChangeLog
from meitapo.agent.workspace import AccessNeeded, PathError, Policy

MAX_FILE_BYTES = 1_000_000
READ_LINES = 300
LIST_LIMIT = 200
MISSING_LIST = 40  # names shown when a file the model named is not there
MATCH_LIMIT = 50
EDIT_HELP_LINES = 60  # a file this short is shown whole when an edit misses
FIND_LIMIT = 100
LIVE_EVERY = 0.25  # seconds between updates of a running command's output
OUTPUT_LIMIT = 4000  # characters of command output the model sees (the end, where errors are)
COMMAND_TIMEOUT = 120
SETTLE_AFTER = 6.0  # seconds without output after which a command that announced a server is stopped
SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache"}


def _fn(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


_PATH = {"type": "string", "description": "absolute path or ~/..."}
TOOL_SPECS = [
    _fn("list_dir", "List files and folders.", {"path": _PATH}, ["path"]),
    _fn(
        "read_file",
        f"Read a text file, {READ_LINES} lines at a time.",
        {"path": _PATH, "start_line": {"type": "integer", "description": "first line to read, from 1"}},
        ["path"],
    ),
    _fn(
        "find_files",
        "Find files by name pattern, e.g. *.py or **/test_*.py, under a folder.",
        {"pattern": {"type": "string"}, "path": _PATH},
        ["pattern", "path"],
    ),
    _fn(
        "search_files",
        "Find lines containing a text (case-insensitive) in a file, or in the files under a folder.",
        {"text": {"type": "string"}, "path": _PATH},
        ["text", "path"],
    ),
    _fn(
        "write_file",
        "Create a file (and its folders) or replace its whole content.",
        {"path": _PATH, "content": {"type": "string"}},
        ["path", "content"],
    ),
    _fn(
        "edit_file",
        "Replace one exact, unique piece of text in a file.",
        {"path": _PATH, "old_text": {"type": "string"}, "new_text": {"type": "string"}},
        ["path", "old_text", "new_text"],
    ),
    _fn(
        "run_command",
        "Run a shell command (bash) in a folder and get its output, e.g. to run a script or tests.",
        {"command": {"type": "string"}, "cwd": _PATH},
        ["command", "cwd"],
    ),
    _fn(
        "web_search",
        "Search the internet. Returns titles, addresses and short excerpts.",
        {"query": {"type": "string"}},
        ["query"],
    ),
    _fn(
        "read_page",
        f"Read a web page as text, {web.PAGE_CHARS} characters at a time.",
        {"url": {"type": "string"}, "start": {"type": "integer", "description": "first character to read, from 0"}},
        ["url"],
    ),
]


# Actions that steer the task instead of touching files: ask the user, or hand a build to
# the guided workflow. A reply in words is the answer (decision 18). app/chat/ handles
# them; Toolbox never sees them.
CONTROL_SPECS = [
    _fn(
        "ask_user",
        "Ask the user to decide what you cannot: a choice, missing information, or what to do when "
        "you are stuck. Give 2-4 short options when you can.",
        {"question": {"type": "string"}, "options": {"type": "array", "items": {"type": "string"}, "maxItems": 4}},
        ["question"],
    ),
    _fn(
        "build_project",
        "Create a new program, app or website from scratch: all its files, its dependencies, and a "
        "trial run, done by Meitapo step by step.",
        {"request": {"type": "string", "description": "what to build, and in which folder"}},
        ["request"],
    ),
]
# `answer` is no longer offered (words are the answer), but models still call it: from
# habit, from older chats, or in their own format. It ends the task like words do.
CONTROL_TOOLS = {spec["function"]["name"] for spec in CONTROL_SPECS} | {"answer"}
# update_plan keeps the task's checklist (agent/plan.py); app/chat/ handles it, as the
# controls: it touches no file.
STEP_SPECS = TOOL_SPECS + [plan.SPEC] + CONTROL_SPECS

LANGUAGES = {
    "uk": "Ukrainian", "en": "English", "pl": "Polish", "de": "German", "fr": "French", "es": "Spanish",
    "it": "Italian", "pt": "Portuguese", "cs": "Czech", "ro": "Romanian", "nl": "Dutch", "tr": "Turkish",
}  # fmt: skip


def system_language() -> str | None:
    """The desktop's language, e.g. "Ukrainian" for uk_UA.UTF-8."""
    for var in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        code = os.environ.get(var, "").split("_")[0].split(".")[0].lower()
        if code in LANGUAGES:
            return LANGUAGES[code]
    return None


def system_prompt(
    policy: Policy, language: str | None = None, about: str = "", scope: str = "", rules: str = ""
) -> str:
    """Short and action-oriented: small models echo rule-like sentences
    instead of following them (measured with Qwen3 1.7B). `about`: facts about the
    running model (which one, where, how fast), which only the app knows. `scope`: the
    project (and feature) the chat is about, fixed for the chat. `rules`: the user's and
    the project's instructions (agent/instructions.py), last, so they win over the
    app's defaults (a project may want answers in English)."""
    # Nothing that changes during a chat (like granted folders) goes in here: the prompt
    # is the start of every request, and the prompt cache keys on it. `about` changes
    # only with the model, and a new model server starts with an empty cache anyway.
    return (
        "You are Meitapo, a helpful assistant running on the user's own computer "
        f"({platform.system()}), with tools to work with their files and run commands.\n"
        + (f"{about}\n" if about else "")
        +
        f"The user's home folder is {policy.home} (also written ~).\n"
        + (f"{scope}\n" if scope else "")
        + "To act, call a tool. Use the tools on files and folders directly, with full paths: "
        "to change a file, call read_file, then edit_file; to run something, run_command; to look "
        "something up on the internet, web_search, then read_page. To fix a "
        "failing test or command, run it, read the error and the code it points to, find the cause, and "
        "change the code that causes it (not the test, not comments), then run it again. "
        "Never write a tool call or its result in words: only a call does something, and only its result "
        "says what happened. Do not apologise: say what failed and make the next step. "
        "The app asks the user to approve changes and commands, so just call the tool. "
        "For a request with several parts, first call update_plan with its steps, then work through "
        "them in order and mark each one done with update_plan as soon as it is done. "
        "For an ambiguity that does not block the work, state a brief assumption and proceed; ask the user "
        "only when their answer would change a consequential decision. Never claim a file, test, or step is "
        "done unless a tool result shows it. For Python projects, keep installs in the project's .venv. "
        "When the task is done, or for a question you can answer now, reply in words (say what you "
        "did). Call ask_user when you need the user's decision or are stuck; build_project to create "
        "a new program from scratch. "
        # Small models ignore "the user's language"; naming it works (Qwen3 1.7B answered
        # Ukrainian requests in English before).
        + (f"Reply in {language} unless the user writes in another language." if language else "Reply in the user's language.")
        + (f"\n\n{rules}" if rules else "")
    )


# Said in the language itself, at the end of the user's message: the only place a small
# model reliably follows it (Qwen3 1.7B answered a Ukrainian question in English with the
# language named in the system prompt).
LANGUAGE_REMINDERS = {"Ukrainian": "(Відповідай українською.)"}
_CYRILLIC_LANGUAGES = {"Ukrainian", "Russian", "Belarusian", "Bulgarian", "Serbian", "Macedonian"}


def language_reminder(language: str | None, text: str) -> str:
    """A line to append to a user's message, or "" when the user wrote in another script
    (an English question on a Ukrainian desktop gets an English answer)."""
    if not language:
        return ""
    if language in _CYRILLIC_LANGUAGES and not re.search(r"[\u0400-\u04ff]", text):
        return ""
    return LANGUAGE_REMINDERS.get(language, f"(Reply in {language}.)")


def _lines_of(text: str, needle: str) -> str:
    """Where a text is in a file, by line, as facts for the model's next edit: "line 3", or
    "line 3 and line 7" ("line 3 (2 times)" when a line has it twice)."""
    spots = Counter(text.count("\n", 0, match.start()) + 1 for match in re.finditer(re.escape(needle), text))
    return " and ".join(f"line {n}" + (f" ({k} times)" if k > 1 else "") for n, k in sorted(spots.items()))


@dataclass(frozen=True)
class Command:
    command: str
    cwd: Path
    shown_cwd: str
    # Set by the app once the command is approved: None runs it as it is (no sandbox here).
    confinement: sandbox.Confinement | None = None


@dataclass
class ToolResult:
    output: str = ""  # what the model reads next
    change: Change | None = None  # a write waiting for approval
    applied: bool = False  # the change was applied at once (folder trusted with "auto")
    access: AccessNeeded | None = None  # a folder the user must allow first
    command: Command | None = None  # a command waiting for approval
    web: web.WebRequest | None = None  # a search or page read waiting for approval
    failed: bool = False
    # Said before the result, however the change ends (applied at once, approved, rejected):
    # what the app did with the call (the file it changed instead, line breaks it read).
    note: str = ""
    # For the window, as numbers (the output is English for the model): what the call found.
    counts: dict[str, int] = field(default_factory=dict)


BREAKS_NOTE = (
    "Note: {field} had line breaks written as the two characters \\n outside any string; "
    "they were taken as line breaks. Write a line break as a line break in the text. "
)


# A port left to be filled in, outside quotes: a server's `--port {port}`, not a search for the text itself
# (`grep '{port}'`) and not the shell's `${port}`.
QUOTED = re.compile(r"""'[^']*'|"(?:\\.|[^"\\])*\"""")
_PORT_TO_FILL = re.compile(r"(?<!\$)\{port\}")


def _with_breaks(target: Path, text: str, whole: Callable[[str], str], field: str) -> tuple[str, str]:
    """`text`, or the same with the line breaks it wrote as `\\n` made real (escapes.py),
    and the note that says so. Where the file's language can be checked, the change is
    kept only if the file it gives parses and the text as written would not."""
    fixed = escapes.unescaped(text)
    if fixed is None:
        return text, ""
    if codecheck.parses(target, whole(fixed)) is False or codecheck.parses(target, whole(text)) is True:
        return text, ""
    return fixed, BREAKS_NOTE.format(field=field)


class Toolbox:
    def __init__(self, policy: Policy, changes: ChangeLog, chat_id: str) -> None:
        self.policy = policy
        self.changes = changes
        self.chat_id = chat_id

    def run(self, name: str, arguments: str) -> ToolResult:
        try:
            args = json.loads(arguments or "{}")
            if not isinstance(args, dict):
                raise ValueError("arguments must be a JSON object")
            handler = getattr(self, f"_{name}", None)
            if name not in {spec["function"]["name"] for spec in TOOL_SPECS} or handler is None:
                raise ValueError(f"unknown tool {name}")
            return handler(**args)
        except (PathError, ValueError, TypeError, OSError, ChangeError) as exc:
            return ToolResult(f"Error: {exc}", failed=True)

    def _readable(self, path: str) -> Path | ToolResult:
        real = self.policy.locate(path)
        if self.policy.holds_values(real):
            tomodel.current().withheld("read", self.policy.show(real), self.chat_id)
            raise PathError(self.policy.values_refusal(real))  # its name is listed; what it holds is not read
        needed = self.policy.check_read(real)
        return ToolResult(access=needed) if needed else real

    # -- reading ----------------------------------------------------------------

    def _list_dir(self, path: str = "~") -> ToolResult:
        target = self._readable(path)
        if isinstance(target, ToolResult):
            return target
        if not target.is_dir():
            raise ValueError(f"{path} is not a folder")
        entries = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        lines = [f"{e.name}/" if e.is_dir() else f"{e.name}  ({_size(e)})" for e in entries[:LIST_LIMIT]]
        more = f"\n… and {len(entries) - LIST_LIMIT} more" if len(entries) > LIST_LIMIT else ""
        return ToolResult(
            f"{self.policy.show(target)}/\n" + ("\n".join(lines) or "(empty)") + more, counts={"entries": len(entries)}
        )

    def _missing(self, path: str, target: Path) -> ValueError:
        """A file that is not there, with what is: small models guess names (app.js for
        main.js, src/ for lib/). Lists the nearest existing folder if it may be read."""
        folder = next((p for p in target.parents if p.is_dir()), None)
        if folder is None or self.policy.check_read(folder) is not None:
            return ValueError(f"{path} does not exist")
        names = sorted(e.name + ("/" if e.is_dir() else "") for e in folder.iterdir())
        close = difflib.get_close_matches(target.name, [n.rstrip("/") for n in names], n=1, cutoff=0.6)
        hint = f" Did you mean {self.policy.show(folder / close[0])}?" if close else ""
        shown = ", ".join(names[:MISSING_LIST]) + (", …" if len(names) > MISSING_LIST else "") or "(empty)"
        return ValueError(f"{path} does not exist. {self.policy.show(folder)}/ has: {shown}.{hint}")

    def _read_file(self, path: str, start_line: int = 1) -> ToolResult:
        target = self._readable(path)
        if isinstance(target, ToolResult):
            return target
        if not target.exists():
            raise self._missing(path, target)
        lines = _text(target).splitlines()
        start = max(1, int(start_line))
        chunk = lines[start - 1 : start - 1 + READ_LINES]
        end = start + len(chunk) - 1
        header = f"{self.policy.show(target)} — lines {start}-{end} of {len(lines)}"
        more = f"\n[more: read_file with start_line={end + 1}]" if end < len(lines) else ""
        return ToolResult(header + "\n" + "\n".join(chunk) + more, counts={"lines": len(lines), "from": start, "to": end})

    def _find_files(self, pattern: str, path: str = "~") -> ToolResult:
        root = self._readable(path)
        if isinstance(root, ToolResult):
            return root
        name_only = "/" not in pattern.replace("**/", "")
        # A pattern with folders matches the path from the folder searched, or the end of
        # the whole path: Qwen3 1.7B searched ~/x/inventory for "inventory/core.py", was
        # told "no files found" for a file that was there, and asked the user.
        if pattern.startswith("~/"):
            pattern = (self.policy.home / pattern[2:]).as_posix()
        tail = pattern if pattern.startswith("/") else "*/" + pattern.removeprefix("./")
        found: list[str] = []
        for folder, dirs, files in os.walk(root):
            dirs[:] = self._walked(folder, dirs)
            for file in sorted(files):
                full = Path(folder) / file
                if not self.policy.listed(full):  # a secret file is named here: its content is not read
                    continue
                relative = full.relative_to(root).as_posix()
                if (
                    fnmatch.fnmatch(file, pattern.replace("**/", ""))
                    if name_only
                    else fnmatch.fnmatch(relative, pattern) or fnmatch.fnmatch(full.as_posix(), tail)
                ):
                    found.append(self.policy.show(full))
                    if len(found) >= FIND_LIMIT:
                        return ToolResult(
                            "\n".join(found) + f"\n[stopped at {FIND_LIMIT} files]", counts={"found": len(found), "more": 1}
                        )
        return ToolResult("\n".join(found) or "no files found", counts={"found": len(found)})

    def _search_files(self, text: str, path: str = "~") -> ToolResult:
        root = self._readable(path)
        if isinstance(root, ToolResult):
            return root
        needle = text.lower()
        if not needle:
            raise ValueError("empty search text")
        matches: list[str] = []
        # A file is searched itself (os.walk of a file finds nothing: "no matches" would be false).
        walk = [(str(root.parent), [], [root.name])] if root.is_file() else os.walk(root)
        for folder, dirs, files in walk:
            dirs[:] = self._walked(folder, dirs)
            for file in sorted(files):
                full = Path(folder) / file
                if not self.policy.reachable(full):
                    continue
                try:
                    content = _text(full)
                except ValueError:
                    continue  # binary or too big
                for number, line in enumerate(content.splitlines(), 1):
                    if needle in line.lower():
                        matches.append(f"{self.policy.show(full)}:{number}: {line.strip()[:200]}")
                        if len(matches) >= MATCH_LIMIT:
                            return ToolResult(
                                "\n".join(matches) + f"\n[stopped at {MATCH_LIMIT} matches]", counts=_found(matches, more=True)
                            )
        # Only the lines are searched, never file names: Qwen3 1.7B searched for "check_stats.py",
        # was told "no matches", and concluded the file was not there. It was: the check ran.
        none = f'no line in {self.policy.show(root)} contains "{text}" (file names are not searched; find_files finds a file by its name)'
        return ToolResult("\n".join(matches) or none, counts=_found(matches))

    def _walked(self, folder: str, dirs: list[str]) -> list[str]:
        """The subfolders a walk goes into: not skipped ones, hidden ones, or ones that
        are secret or Meitapo's own."""
        return sorted(
            d for d in dirs
            if d not in SKIP_DIRS and not d.startswith(".") and self.policy.reachable(Path(folder) / d)
        )  # fmt: skip

    # -- writing and commands (need the user) -----------------------------------------

    def owner_of(self, target: Path, old_text: str) -> Path | None:
        """The one other project file that has old_text exactly once, or None."""
        places = self._places(target, old_text)
        return places[0] if len(places) == 1 else None

    def _places(self, target: Path, old_text: str) -> list[Path]:
        """Project files near target (not target) that have old_text exactly once."""
        needle = old_text.strip()
        if not needle:
            return []
        found = []
        for path in facts.code_files(target.parent)[:100]:
            if path == target or not self.policy.reachable(path) or self.policy.check_read(path) is not None:
                continue
            try:
                text = _text(path)
            except (ValueError, OSError):
                continue
            if text.count(old_text) == 1:
                found.append(path)
        return found

    def _edit_help(self, target: Path, old_text: str, current: str) -> str:
        """Exact facts after old_text was not found, so the next call can be right: the
        project file that does contain it (small models mix up which file a line is in),
        else the file itself (short) or its lines most like old_text."""
        needle = old_text.strip()
        places = []
        for path in facts.code_files(target.parent)[:100]:
            if path == target or not self.policy.reachable(path) or self.policy.check_read(path) is not None:
                continue
            try:
                text = _text(path)
            except (ValueError, OSError):
                continue
            if needle and text.count(needle) == 1:
                places.append(f"{self.policy.show(path)} (line {text[: text.index(needle)].count(chr(10)) + 1})")
        if places:
            return f" That text is in {', '.join(places[:3])}: use that path if you meant it."
        lines = current.splitlines()
        if len(lines) <= EDIT_HELP_LINES:
            return f" Copy old_text exactly from the file as it is now:\n{current}"
        first = next((line for line in needle.splitlines() if line.strip()), "")
        close = difflib.get_close_matches(first, lines, n=3, cutoff=0.5) if first else []
        if close:
            return " The most similar lines in the file:\n" + "\n".join(close)
        return " Read the file first and copy old_text exactly."

    def _checked_write(self, path: str) -> tuple[Path, bool]:
        """Where a write goes and whether it may skip approval; a file of secret values is refused and noted."""
        target = self.policy.locate(path)
        if self.policy.holds_values(target):
            tomodel.current().withheld("write", self.policy.show(target), self.chat_id)
        return target, self.policy.check_write(target)

    def _write_file(self, path: str, content: str) -> ToolResult:
        target, auto = self._checked_write(path)
        _no_stand_in(content, "content")
        if target.is_dir():
            raise ValueError(f"{path} is a folder")
        if target.exists():
            _text(target)  # refuse to overwrite binary or huge files
        content, note = _with_breaks(target, content, lambda text: text, "content")
        return self._propose(target, content, auto, note)

    def _edit_file(self, path: str, old_text: str, new_text: str) -> ToolResult:
        target, auto = self._checked_write(path)
        if not old_text.strip() and (not target.exists() or (target.is_file() and not target.stat().st_size)):
            return self._write_file(path, new_text)  # nothing to replace, where there is nothing: new_text is the file
        if not target.exists():
            raise self._missing(path, target)
        current = _text(target)
        if redact.STAND_IN.search(old_text) or redact.STAND_IN.search(new_text):
            old_text, new_text = self._with_secrets(path, current, old_text, new_text)
        notes = ""
        if old_text and current.count(old_text) == 0:
            fixed = escapes.unescaped(old_text)
            if fixed is not None and current.count(fixed) == 1:
                old_text, notes = fixed, BREAKS_NOTE.format(field="old_text")
        count = current.count(old_text) if old_text else 0
        if count == 1:
            new_text, note = _with_breaks(target, new_text, lambda text: current.replace(old_text, text, 1), "new_text")
            notes += note
        # Whether old_text is there is said first: Qwen3 1.7B sent the same text in both
        # for a line the file does not have (`def load_items():`, the file's has `path`),
        # and "the same as old_text" told it nothing about the file.
        if old_text == new_text and (count == 1 or self.owner_of(target, old_text) is not None):
            raise ValueError("new_text is the same as old_text, so nothing would change: put the corrected code in new_text")
        if count == 0 and (owner := self.owner_of(target, old_text)) is not None:
            # Small models mix up which file a line is in (Qwen3 1.7B: the line it meant
            # was in stats.py, the path it gave check_stats.py, even after being told). The
            # text is in one project file only: that is the file it meant. The user still
            # sees the real path on the change.
            other = _text(owner)
            new_text, note = _with_breaks(owner, new_text, lambda text: other.replace(old_text, text, 1), "new_text")
            moved = f"old_text is not in {path}; it is in {self.policy.show(owner)}, so that file was changed. "
            return self._propose(owner, other.replace(old_text, new_text, 1), self.policy.check_write(owner), moved + notes + note)
        if count != 1:
            found = "not found" if count == 0 else f"found {count} times, at {_lines_of(current, old_text)}; include more surrounding text"
            hint = self._edit_help(target, old_text, current) if count == 0 else ""
            raise ValueError(f"old_text must appear exactly once in {path}: {found}.{hint}")
        return self._propose(target, current.replace(old_text, new_text, 1), auto, notes)

    def _with_secrets(self, path: str, current: str, old_text: str, new_text: str) -> tuple[str, str]:
        """An edit that holds `[hidden: ...]` stand-ins, with the file's own secrets in their places (`redact.put_back`).
        The secret stays in the file and the model does not learn it. Else a refusal that says what to write."""
        shown = tomodel.current().shown(current)[0]
        real = redact.put_back(current, shown, old_text, new_text)
        if real is not None:
            return real
        fact = "a [hidden: ...] stand-in is in the place of a secret you are not shown, which stays in the file. "
        if redact.STAND_IN.findall(old_text) != redact.STAND_IN.findall(new_text):
            raise ValueError(fact + "old_text and new_text must hold the same stand-ins in the same order: copy each into new_text where its secret stays")
        if (count := shown.count(old_text)) > 1:
            raise ValueError(
                f"{fact}old_text must appear exactly once in {path}: found {count} times, at {_lines_of(shown, old_text)}; "
                "include more surrounding text"
            )
        if count:
            raise ValueError(
                fact + "This edit changes the lines of more than one secret, and which secret goes where is not clear from it: "
                "make one edit for each line that holds one secret"
            )
        raise ValueError(f"{fact}old_text is not in {path} as it is now: read the file and copy the lines, with their stand-ins")

    def _propose(self, target: Path, after: str, auto: bool, note: str = "") -> ToolResult:
        change = self.changes.propose(self.chat_id, target, self.policy.show(target), after)
        if change.before == change.after:
            self.changes.reject(change.id)
            return ToolResult(note + "No change: the file already has this content.")
        if auto:
            change = self.changes.apply(change.id)
            return ToolResult(note + applied_message(change, self.policy), change=change, applied=True, note=note)
        return ToolResult(change=change, note=note)

    def _run_command(self, command: str, cwd: str = "~") -> ToolResult:
        if not command.strip():
            raise ValueError("empty command")
        if _PORT_TO_FILL.search(QUOTED.sub("", command)):
            raise ValueError(
                "{port} is a placeholder Meitapo fills in when it starts a server to check it; run_command does not "
                "fill it, and cannot leave a server running. Change the code, then reply in words: Meitapo starts the "
                "program and checks it"
            )
        folder = self.policy.locate(cwd)
        if not folder.exists():
            # Facts and the way on: a project's new folder does not exist before its first file.
            raise ValueError(
                f"{self.policy.show(folder)} does not exist yet. write_file creates a file together with its "
                "folders; or run the command in a folder that exists (mkdir -p makes new ones)"
            )
        if not folder.is_dir():
            raise ValueError(f"{cwd} is not a folder")
        return ToolResult(command=Command(command=command, cwd=folder, shown_cwd=self.policy.show(folder)))


    # -- the internet (needs the user: it sends the query or address out) -----------------

    def _web_search(self, query: str) -> ToolResult:
        if not query.strip():
            raise ValueError("empty query")
        return ToolResult(web=web.WebRequest(kind="search", target=" ".join(query.split())))

    def _read_page(self, url: str, start: int = 0) -> ToolResult:
        url = url.strip()
        if not url.startswith(("http://", "https://")):
            raise ValueError(f"not a web address: {url} (it must start with http:// or https://)")
        return ToolResult(web=web.WebRequest(kind="page", target=url, start=max(0, int(start))))


def applied_message(change: Change, policy: Policy | None = None) -> str:
    """What a write did; with `policy`, also what is wrong in the file as written
    (`agent/codecheck.py`), so the model fixes it at once."""
    summary = change.summary()
    verb = "Created" if summary["new_file"] else "Changed"
    text = f"{verb} {change.shown_path} (+{summary['added']} -{summary['removed']} lines)."
    if not summary["new_file"] and codecheck.same_code(Path(change.path), change.before or "", change.after):
        text += (
            " Only comments and blank lines changed: the code runs exactly as before, so nothing it does, and "
            "no check's result, can change."
        )
    if policy is not None:
        text += codecheck.report(
            Path(change.path), change.after, policy.base or policy.home, change.shown_path, before=change.before,
            project=policy.base,
        )
    return text


def run_command(
    command: Command,
    timeout: float = COMMAND_TIMEOUT,
    on_output: Callable[[str], None] | None = None,
    stop: threading.Event | None = None,
    settle: Callable[[str], bool] | None = None,
    settle_after: float = SETTLE_AFTER,
) -> tuple[int | None, str]:
    """Run an approved command; returns (exit code, or None when it was stopped: the
    timeout, or `stop` set by the user, or `settle`: the output so far says what the command was run for is
    done and it has been quiet for `settle_after` seconds, as a server that said where it listens is; the
    output's end).

    It ends when it exits and its output closes, as `communicate` would, all within the
    timeout; past it, or on `stop`, its whole group is stopped. (A program it starts in the
    background with its output closed is not waited for, as before.) `on_output` gets the output so far while it runs (at most every LIVE_EVERY
    seconds, from another thread), so the user sees a long command work."""
    line: list[str] | str = ["bash", "-lc", command.command] if os.name == "posix" else command.command
    if command.confinement is not None:
        line = sandbox.argv(command.confinement, command.command, command.cwd)
    process = subprocess.Popen(
        line,
        cwd=command.cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        start_new_session=os.name == "posix",
        shell=os.name != "posix",
    )
    kept = bytearray()  # the end of the output; a command may print gigabytes
    cut = False
    show = on_output
    last_output = [time.monotonic()]

    def read() -> None:
        nonlocal cut, show
        assert isinstance(process.stdout, io.BufferedReader)  # a pipe with Popen's default buffer
        last = 0.0
        while data := process.stdout.read1(65536):
            kept.extend(data)
            last_output[0] = time.monotonic()
            if len(kept) > 8 * OUTPUT_LIMIT:
                del kept[: len(kept) - 4 * OUTPUT_LIMIT]
                cut = True
            if show is not None and time.monotonic() - last >= LIVE_EVERY:
                last = time.monotonic()
                try:
                    show(_tail(bytes(kept), cut))
                except Exception:  # the window went away: the command goes on, the pipe drains
                    show = None

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout
    code: int | None = None
    while time.monotonic() < deadline and not (stop is not None and stop.is_set()):
        if settle is not None and time.monotonic() - last_output[0] >= settle_after and settle(_tail(bytes(kept), cut)):
            break
        if reader.is_alive():
            reader.join(0.1)
            continue
        try:
            code = process.wait(0.1)  # the output closed; the program may still run
            break
        except subprocess.TimeoutExpired:
            continue
    if code is None and not reader.is_alive():
        code = process.poll()  # it ended in the last moment before the deadline
    if code is None or (stop is not None and stop.is_set()):
        _stop_group(process)
        reader.join(5)  # a program that left the group may keep the output open
    return code, _end(bytes(kept), cut, command.cwd)


def _stop_group(process: subprocess.Popen[bytes]) -> None:
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass  # the group is gone already
    else:
        process.kill()
    try:
        process.wait(5)
    except subprocess.TimeoutExpired:
        pass


def _found(matches: list[str], more: bool = False) -> dict[str, int]:
    """Matches ("path:line: text") and the files they are in."""
    files = {found.group(1) for m in matches if (found := re.match(r"(.*?):\d+: ", m))}
    counts = {"found": len(matches), "files": len(files)}
    return {**counts, "more": 1} if more else counts


_CUT = "[… earlier output cut]\n"


def _tail(data: bytes, cut: bool) -> str:
    """The end of an output that still comes: asked for again and again, so nothing is looked up for it."""
    text = data.decode(errors="replace")
    return _CUT + text[-OUTPUT_LIMIT:] if cut or len(text) > OUTPUT_LIMIT else text


def _end(data: bytes, cut: bool, root: Path) -> str:
    """The end of a finished command's output, with the lines that name the project's own files (facts.end_of)."""
    text = data.decode(errors="replace")
    if not cut and len(text) <= OUTPUT_LIMIT:
        return text
    return _CUT + facts.end_of(text, OUTPUT_LIMIT, root).removeprefix("[…]\n") + "\n" * text.endswith("\n")


def _size(path: Path) -> str:
    try:
        n = float(path.stat().st_size)
    except OSError:
        return "?"
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def _no_stand_in(text: str, field: str) -> None:
    """The model saw `[hidden: token]` where the file has a secret. Written back, it would replace the secret with
    its name: refused, with what to do instead (decision 120)."""
    if redact.STAND_IN.search(text):
        raise ValueError(
            f"{field} has a [hidden: ...] stand-in, which stands for a secret the model is not shown: written, it would "
            "replace the secret in the file. Use edit_file for the lines that change: old_text as you see it, stand-ins too, "
            "and new_text with the same stand-ins; the secrets stay. A whole file written here would lose every secret in it"
        )


def _text(path: Path) -> str:
    if not path.is_file():
        raise ValueError(f"{path.name} is not a file")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError(f"{path.name} is larger than {MAX_FILE_BYTES // 1_000_000} MB")
    data = path.read_bytes()
    if b"\0" in data[:8192]:
        raise ValueError(f"{path.name} is a binary file")
    # Lines end in "\n", as everywhere the app reads a file (changes._read): the model
    # reads a CRLF file as lines, and its old_text spanning lines must match. The file
    # keeps its own line endings when written (changes._write).
    return data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
