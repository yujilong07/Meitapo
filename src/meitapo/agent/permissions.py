"""The user's rules for commands: run without asking, or never run.

Every command is approved by the user. A rule is that approval given in advance, as
Claude Code's `permissions.allow` / `deny`: `pytest *` runs any pytest without asking,
`rm *` is never run. Rules live in Meitapo's settings, which the model can never reach;
they are made only by the user (the settings page, or "always allow" on a command card).

A pattern is a command's words; a last word `*` stands for any further words (none
too). Words are compared after the shell's quoting is read, so `pytest *` matches
`pytest -q 'tests/a b.py'` and never `pytestx` or `pytest; rm -rf ~`.

The command the model sends is a whole shell line. It runs without asking only when the
app can read all of it, and every simple command in it is allowed:

    `a && b`, `a; b`, `a | b`, `a || b`     each part must be allowed (`cd DIR` needs no rule)
    `$VAR`, `$(...)`, backquotes, `(...)`  never without asking: the words are not known
    `> file`, `< file`, `<<`               never without asking: they write and read files
                                           outside the diffs (`2>&1`, `>/dev/null` are fine)
    `NAME=value cmd`                       never without asking (`PATH=...`, `LD_PRELOAD=...`)
    a word that names a secret or          never without asking: a rule never opens what
    Meitapo's own data (`~/.ssh/...`)      the model may not read (the user still decides)

On Windows the line goes to cmd, which reads it differently: `\\` is part of a path, `'`
quotes nothing, `%VAR%` and `!VAR!` expand, `^` escapes. There `'`, `%`, `!` and `^` make
a line unread (asked), and `\\` is an ordinary character.

A deny rule refuses a command when any part of it matches, read the same way or, when
the line cannot be read, word by word between its operators. A rule with a folder counts
only for commands that run in it (after any `cd`).

What a rule does not do: an allowed program still runs with the user's rights, so
`pytest *` runs whatever the tests do. Rules decide whether to ask, not what the code may
touch; a sandboxed shell is a separate step (README roadmap, point 7).

Pure: text and paths in, a verdict out (the paths are resolved and globbed, never opened).
"""

from __future__ import annotations

import glob
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

Effect = Literal["allow", "deny"]
PATTERN_CHARS = 300
ANY = "*"
# Programs that run what their next words say: a rule for the bare name would allow any
# code, so the suggestion keeps the word after it (`python3 report.py *`, `npx vite *`).
RUNNERS = {
    "bash", "sh", "zsh", "dash", "fish", "python", "python3", "node", "deno", "bun", "ruby", "perl",
    "php", "npx", "pnpx", "bunx", "uv", "uvx", "pipx", "env", "xargs", "nohup", "time", "timeout",
    "nice", "command", "busybox", "java", "go", "cargo", "dotnet",
}  # fmt: skip
# Never suggested: they run anything, as anyone (a rule can still be typed in the settings).
NEVER_SUGGESTED = {"sudo", "su", "doas", "pkexec", "eval", "exec", "source", ".", "builtin"}
SUGGESTED_WORDS = 3
_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.:@+-]*$")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_GLOB = re.compile(r"[*?\[]")
_SEPARATORS = re.compile(r"&&|\|\||[;&|\n()`]|\$\(")
GLOB_LIMIT = 2000  # paths a word's pattern is checked against; past it: ask
_POSIX = os.name == "posix"  # bash reads the line (agent/tools.py run_command); else cmd
_CMD_UNREAD = "'%!^"


class CommandRule(BaseModel):
    """One rule. Kept leniently (settings must load whatever they hold): a pattern the app
    cannot read allows nothing; as a deny rule it is still matched word by word."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    pattern: str
    effect: Effect = "allow"
    folder: str = ""  # absolute; "" counts everywhere


@dataclass(frozen=True)
class Verdict:
    decision: Literal["allow", "deny", "ask"]
    rules: tuple[str, ...] = ()  # the patterns that decided ("allow": one per part)
    # "ask": the rules that would let this command run without asking next time (one per
    # part not yet allowed); empty when no rule may (`$(...)`, a secret path, `sudo`).
    suggest: tuple[str, ...] = ()


def pattern_error(pattern: str) -> str | None:
    """Why `pattern` cannot be a rule, or None when it can."""
    text = pattern.strip()
    if not text:
        return "empty"
    if len(text) > PATTERN_CHARS:
        return "too long"
    parts = _lex(text)
    if parts is None or len(parts) != 1:
        return "one simple command: no operators, variables or redirections"
    words = parts[0]
    if ANY in words[:-1] or words == [ANY]:
        return "* only as the last word, after the command's name"
    return None


def judge(
    command: str,
    cwd: Path,
    rules: Sequence[CommandRule],
    *,
    home: Path,
    reachable: Callable[[Path], bool],
) -> Verdict:
    """What to do with `command`, run in `cwd`: allowed, denied or asked (with the rules
    that would allow it)."""
    parts = _lex(command)
    denied = _denied(command, parts, cwd, rules, home)
    if denied:
        return Verdict("deny", (denied,))
    if parts is None:
        return Verdict("ask")
    allowing: list[str] = []
    suggest: list[str] = []
    readable = True
    where = cwd
    for words in parts:
        if words[0] == "cd":
            moved = _cd(words, where, home)
            if moved is None or not reachable(moved):
                return Verdict("ask")
            where = moved
            continue
        if _ASSIGNMENT.match(words[0]) or not _paths_ok(words, where, home, reachable):
            return Verdict("ask")
        rule = _matching(words, where, rules, "allow")
        if rule is not None:
            allowing.append(rule.pattern)
            continue
        hint = suggestion(words)
        if hint is None:
            readable = False
        elif hint not in suggest:
            suggest.append(hint)
    if not suggest and readable and allowing:
        return Verdict("allow", tuple(dict.fromkeys(allowing)))
    return Verdict("ask", suggest=_widest(suggest) if readable else ())


def _widest(patterns: Sequence[str]) -> tuple[str, ...]:
    """Without the patterns another one covers (`touch *` covers `touch made *`)."""
    words = {pattern: (_lex(pattern) or [[]])[0] for pattern in patterns}
    return tuple(
        p for p in patterns if not any(q != p and _fits(words[q], words[p][:-1]) for q in patterns)
    )


def suggestion(words: Sequence[str]) -> str | None:
    """The rule offered for one simple command: its name and subcommands, then `*`
    (`pytest -q x.py` -> `pytest *`, `npm run build` -> `npm run build *`). None for a
    program that runs anything (`sudo`, `bash -c`)."""
    name = words[0]
    if Path(name).name in NEVER_SUGGESTED:
        return None
    runner = Path(name).name in RUNNERS
    kept = [name]
    for word in words[1:SUGGESTED_WORDS]:
        if runner and len(kept) == 1:
            if word == "-m" and len(words) > 2 and _NAME.match(words[2]):
                kept += [word, words[2]]  # python3 -m pytest
                break
            if word.startswith("-") or not (_NAME.match(word) or "/" in word):
                return None  # bash -c '...', node -e '...': the code is in the words
            kept.append(word)  # the script or the tool it runs
            continue
        if word.startswith("-") or not _NAME.match(word) or "." in word:
            break
        kept.append(word)
    if runner and len(kept) == 1:
        return None  # `node` alone: a rule for it would allow `node -e ...`
    return " ".join(_quoted(word) for word in kept) + " " + ANY


def _matching(words: Sequence[str], where: Path, rules: Sequence[CommandRule], effect: Effect) -> CommandRule | None:
    for rule in rules:
        if rule.effect != effect or not _in_scope(rule, where):
            continue
        parts = _lex(rule.pattern.strip())
        if parts is not None and len(parts) == 1 and _fits(parts[0], words):
            return rule
    return None


def _fits(pattern: Sequence[str], words: Sequence[str]) -> bool:
    if pattern and pattern[-1] == ANY:
        head = pattern[:-1]
        return bool(head) and list(words[: len(head)]) == list(head)
    return list(words) == list(pattern)


def _in_scope(rule: CommandRule, where: Path) -> bool:
    if not rule.folder:
        return True
    folder = Path(rule.folder)
    return where == folder or folder in where.parents


def _denied(
    command: str, parts: list[list[str]] | None, cwd: Path, rules: Sequence[CommandRule], home: Path
) -> str | None:
    """The deny rule any part of the command matches. Read as the shell would when it can;
    else word by word between operators: a line the app cannot read is still refused by
    the words it plainly holds (`echo $X; rm -rf build`)."""
    if not any(rule.effect == "deny" for rule in rules):
        return None
    pieces: list[tuple[list[str], Path]] = []
    where = cwd
    for words in parts or ():
        if words[0] == "cd":
            where = _cd(words, where, home) or where
        else:
            pieces.append((_command_words(words), where))
    for piece in _SEPARATORS.split(command) if parts is None else ():
        words = _command_words([word.strip("'\"") for word in piece.split()])
        if words:
            pieces.append((words, cwd))
    for words, where in pieces:
        if not words:
            continue
        rule = _matching(words, where, rules, "deny")
        if rule is None:
            rule = _matching_crude(words, where, rules)
        if rule is not None:
            return rule.pattern
    return None


def _command_words(words: list[str]) -> list[str]:
    """The words from the command's name on: `FOO=1 rm -rf x` runs rm."""
    while words and _ASSIGNMENT.match(words[0]):
        words = words[1:]
    return words


def _matching_crude(words: Sequence[str], where: Path, rules: Sequence[CommandRule]) -> CommandRule | None:
    """A deny rule the app cannot read as a shell line still counts, by its plain words."""
    for rule in rules:
        if rule.effect == "deny" and _in_scope(rule, where) and _lex(rule.pattern.strip()) is None:
            if _fits(rule.pattern.split(), words):
                return rule
    return None


def _cd(words: Sequence[str], where: Path, home: Path) -> Path | None:
    """Where `cd` goes, or None when the app cannot tell (`cd -`, `cd a b`)."""
    if len(words) == 1:
        return home
    if len(words) > 2 or words[1] == "-" or _GLOB.search(words[1]):
        return None
    target = _path(words[1], where, home)
    return target.resolve() if target is not None else None


def _paths_ok(words: Sequence[str], where: Path, home: Path, reachable: Callable[[Path], bool]) -> bool:
    """No word names a place the model may not reach (a secret, Meitapo's data), as it is
    written or as its pattern expands. Words that are not paths name nothing that exists
    there, and pass."""
    for word in words:
        values = [word]
        if word.startswith("-") and "=" in word:
            values.append(word.split("=", 1)[1])  # --config=~/.ssh/config
        for value in values:
            if value.startswith("~") and not (value == "~" or value.startswith("~/")):
                return False  # ~user: another user's home
            path = _path(value, where, home)
            if path is None:
                continue
            if not reachable(path):
                return False
            if _GLOB.search(value):
                matches = glob.iglob(str(path), include_hidden=True)
                for count, match in enumerate(matches):
                    if count >= GLOB_LIMIT or not reachable(Path(match)):
                        return False
    return True


def _path(word: str, where: Path, home: Path) -> Path | None:
    if not word:
        return None
    if word == "~" or word.startswith("~/"):
        return home / word[2:]
    return where / word  # an absolute word replaces `where`


def _quoted(word: str) -> str:
    return word if _NAME.match(word) or re.fullmatch(r"[A-Za-z0-9_./:@+-]+", word) else "'" + word.replace("'", "'\\''") + "'"


def _lex(command: str) -> list[list[str]] | None:
    """The simple commands of a shell line, each as its words after quoting is read; None
    when the line holds what the app does not read (expansions, subshells, file
    redirections, an open quote). Operators `&&`, `||`, `;`, `|`, `&` and line breaks
    separate the commands; `2>&1` and `>/dev/null` are dropped; a `#` comment ends a line."""
    if not _POSIX:
        if any(ch in command for ch in _CMD_UNREAD):
            return None
        command = command.replace("\\", "\x00")  # a path's separator: kept as written
    parts: list[list[str]] = []
    words: list[str] = []
    word: str | None = None  # None: no word started (an empty '' is a word)
    quote = ""
    i, n = 0, len(command)

    def end_word() -> None:
        nonlocal word
        if word is not None:
            words.append(word)
            word = None

    def end_part() -> None:
        nonlocal words
        end_word()
        if words:
            parts.append(words)
        words = []

    while i < n:
        ch = command[i]
        if quote == "'":
            if ch == "'":
                quote = ""
            else:
                word = (word or "") + ch
        elif quote == '"':
            if ch == '"':
                quote = ""
            elif ch in "$`":
                return None
            elif ch == "\\" and i + 1 < n and command[i + 1] in '"\\$`':
                word = (word or "") + command[i + 1]
                i += 1
            elif ch == "\\" and i + 1 < n and command[i + 1] == "\n":
                i += 1  # a continued line
            else:
                word = (word or "") + ch
        elif ch in "'\"":
            quote = ch
            word = word or ""
        elif ch == "\\":
            if i + 1 >= n:
                return None
            if command[i + 1] != "\n":
                word = (word or "") + command[i + 1]
            i += 1
        elif ch in " \t":
            end_word()
        elif ch == "#" and word is None and _POSIX:
            while i < n and command[i] != "\n":
                i += 1
            continue
        elif ch == ">" or (ch == "&" and command[i + 1 : i + 2] == ">"):
            if word is not None and word.isdigit():
                word = None  # the stream's number: 2>...
            end_word()
            skipped = _redirection(command, i)
            if skipped is None:
                return None
            i = skipped
            continue
        elif ch in ";&|\n":
            end_part()
        elif ch in "$`(){}<":
            return None
        else:
            word = (word or "") + ch
        i += 1
    if quote:
        return None
    end_part()
    if not _POSIX:
        parts = [[w.replace("\x00", "\\") for w in part] for part in parts]
    return parts


def _redirection(command: str, i: int) -> int | None:
    """Past an output redirection the app lets through (`2>&1`, `>&2`, `> /dev/null`,
    `&>/dev/null`); None for one that writes a file."""
    rest = command[i:]
    found = re.match(r"(?:&>>?|>>?)(?:&[0-9-]|\s*/dev/null(?=[\s;&|)]|$))", rest)
    return i + found.end() if found else None


def with_rules(rules: Sequence[CommandRule], new: Sequence[CommandRule]) -> tuple[CommandRule, ...]:
    """`rules` and the `new` ones not already there (the same pattern and folder; a new
    effect replaces the old one in its place)."""
    kept = list(rules)
    for rule in new:
        rule = rule.model_copy(update={"pattern": rule.pattern.strip()})
        same = [i for i, old in enumerate(kept) if (old.pattern, old.folder) == (rule.pattern, rule.folder)]
        if same:
            kept[same[0]] = rule
        else:
            kept.append(rule)
    return tuple(kept)
