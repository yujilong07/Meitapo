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

    `a && b`, `a; b`, `a | b`, `a || b`     each part must be allowed (`cd DIR` needs no rule,
                                           when it surely runs before the next part)
    `$VAR`, `$(...)`, backquotes, `(...)`  never without asking: the words are not known
    `> file`, `< file`, `<<`               never without asking: they write and read files
                                           outside the diffs (`2>&1`, `>/dev/null` are fine)
    `NAME=value cmd`                       never without asking (`PATH=...`, `LD_PRELOAD=...`)
    a word or folder that names or holds   never without asking: a rule never opens what
    a secret or Meitapo's own data         the model may not read (the user still decides);
    (`~/.ssh/...`, `~`, `..` from a project) `grep -r key ~` would read ~/.ssh

On Windows the line goes to cmd, which reads it differently: `\\` is part of a path, `'`
quotes nothing, `%VAR%` and `!VAR!` expand, `^` escapes, `/c` is a switch. There `'`, `%`,
`!` and `^` make a line unread (asked), and `\\` is an ordinary character.

A deny rule is wider than an allow rule, on purpose: refusing a command it meant to allow
costs a step, running one it meant to refuse costs more. It refuses a command when any
part matches, read the same way or, when the line cannot be read, word by word between
its operators; the program however it is named (`/bin/rm`, `RM.EXE`, `r[m]`), past
wrappers (`time rm`, `sudo -u x rm`, `{ rm x; }`), into `bash -lc '...'` and `cmd /c`,
with options between its words (`git -C . push` is `git push *`). A rule with a folder
counts only for commands that run in it (after any `cd`).

What a rule does not do: an allowed program still runs with the user's rights, so
`pytest *` runs whatever the tests do. Rules decide whether to ask, not what the code may
touch; a sandboxed shell is a separate step (README roadmap, point 7).

Pure: text and paths in, a verdict out (the paths are resolved and globbed, never opened).
"""

from __future__ import annotations

import fnmatch
import glob
import os
import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

Effect = Literal["allow", "deny"]
PATTERN_CHARS = 300
ANY = "*"

# -- what "always allow" offers (never wider than the command's own code) -------------
#
# Programs whose words only choose what they look at or test: `prog *`.
WIDE = {
    "ls", "cat", "head", "tail", "wc", "grep", "rg", "tree", "file", "stat", "du", "df", "pwd", "echo",
    "which", "whoami", "date", "diff", "pytest", "jest", "vitest", "mypy", "pyright", "tsc", "eslint",
    "flake8", "pylint",
}  # fmt: skip
# Programs with subcommands: `git status *`, `npm run build *`. Any other program gets the
# exact command: `rm build *` would allow `rm build -rf ~`.
SUBCOMMANDS = {
    "git", "npm", "pnpm", "yarn", "docker", "podman", "kubectl", "pip", "pip3", "poetry", "gradle", "mvn",
    "make", "gh", "terraform", "helm", "flutter", "dart", "mix", "bundle", "rake", "composer", "rustup", "conda",
}  # fmt: skip
_RUN_NAMES = {"npm", "pnpm", "yarn", "bun"}  # `npm run build`: the script's name is kept too
# Programs that run the code their next words name: the suggestion keeps the script or
# module (`python3 report.py *`, `python3 -m pytest *`, `go run main.go *`), none when the
# code is in the words (`bash -c`, `node -e`, `cmd /c`). Versioned names count (python3.12).
_RUNNER = re.compile(
    r"^(?:python|pypy|py|ruby|perl|php|node|nodejs|lua|luajit|julia|rscript|tclsh|osascript|pwsh|powershell"
    r"|cmd|bash|sh|zsh|dash|ksh|fish|deno|bun|npx|pnpx|bunx|uv|uvx|pipx|java|go|cargo|dotnet|busybox)[0-9.]*$"
)
_LAUNCHERS = {"npx", "pnpx", "bunx", "uvx"}  # they run the program in their next words
_RUN_WORDS = {"run", "exec", "x"}  # `uv run X`, `go run X`, `bun x X`: X is what runs
# Programs that run the command in the words after them, and shell keywords before one:
# never offered, and a deny rule looks past them (`time rm`, `xargs rm`, `if …; then rm`).
WRAPPERS = {
    "env", "xargs", "nohup", "time", "timeout", "nice", "ionice", "stdbuf", "command", "builtin", "exec",
    "sudo", "doas", "su", "pkexec", "chroot", "setsid", "taskset", "flock", "watch", "strace", "parallel",
    "if", "then", "elif", "else", "do", "while", "until", "!", "{", "}",
}  # fmt: skip
NEVER_SUGGESTED = WRAPPERS | {"eval", "source", "."}
# Their words can hold code (`find -exec`, awk's system(), sed's `e`): the exact command.
CODE_IN_WORDS = {"find", "awk", "gawk", "mawk", "nawk", "sed", "gsed", "perl"}
_SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish"}

_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.:@+-]*$")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\+?=")
_GLOB = re.compile(r"[*?\[]")
_SEPARATORS = re.compile(r"&&|\|\||[;&|\n()`{}]|\$\(")
# What a line writes rather than runs: a here-document's body, and a quoted text.
_HERE_TEXT = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n(?:.*?\n)??[ \t]*\2[ \t]*(?=\n|\Z)", re.DOTALL)
_QUOTED_TEXT = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"", re.DOTALL)
# A `cd` changes the folder of the next part only between these (`cd x & y` runs cd in the
# background, `cd x | y` in a subshell, `a || cd x; y` may skip it).
_SEQUENCE = {"", "&&", ";", "\n"}
GLOB_LIMIT = 2000  # paths a word's pattern is checked against; past it: ask
_POSIX = os.name == "posix"  # bash reads the line (agent/tools.py run_command); else cmd
_CMD_UNREAD = "'%!^"


class CommandRule(BaseModel):
    """One rule, as the settings keep it (settings.py reads them one by one, leniently);
    the API takes rules strictly (server.py). A pattern the app cannot read allows nothing;
    as a deny rule it is matched word by word."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    pattern: str
    effect: Effect = "allow"
    folder: str = ""  # absolute; "" counts everywhere


@dataclass(frozen=True)
class Verdict:
    decision: Literal["allow", "deny", "ask"]
    rules: tuple[str, ...] = ()  # the patterns that decided ("allow": one per part)
    # "ask": the rules that would let this command run without asking next time (one per
    # part not yet allowed), and the folder each part runs in; empty when no rule may
    # (`$(...)`, a secret path, `sudo`, a pattern a deny rule forbids).
    suggest: tuple[str, ...] = ()
    places: tuple[Path, ...] = ()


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
    encloses: Callable[[Path], bool] = lambda path: False,
) -> Verdict:
    """What to do with `command`, run in `cwd`: allowed, denied or asked (with the rules
    that would allow it). `reachable`: the model may open this path; `encloses`: this
    folder holds something it may not (a secret, Meitapo's data)."""
    split = _split(command)
    denied = _denied(command, split, cwd, rules, home)
    if denied:
        return Verdict("deny", (denied,))
    if split is None:
        return Verdict("ask")
    allowing: list[str] = []
    offers: list[tuple[str, Path]] = []
    readable = True
    where = cwd
    before = ""  # the operator before this part
    for words, after in split:
        if words[0] == "cd":
            moved = _cd(words, where, home)
            if moved is None or before not in _SEQUENCE or after not in _SEQUENCE or not reachable(moved):
                return Verdict("ask")
            where, before = moved, after
            continue
        before = after
        if _ASSIGNMENT.match(words[0]) or _GLOB.search(words[0]):
            return Verdict("ask")
        if encloses(where) or not _paths_ok(words, where, home, reachable, encloses):
            return Verdict("ask")
        rule = _matching(words, where, rules, "allow")
        if rule is not None:
            allowing.append(rule.pattern)
            continue
        hint = suggestion(words)
        if hint is None or _forbidden(hint, where, rules, home):
            readable = False  # no rule may allow this part: none is offered for the others
        elif (hint, where) not in offers:
            offers.append((hint, where))
    if not offers and readable and allowing:
        return Verdict("allow", tuple(dict.fromkeys(allowing)))
    if not readable:
        return Verdict("ask")
    kept = _widest(offers)
    return Verdict("ask", suggest=tuple(p for p, _ in kept), places=tuple(w for _, w in kept))


def holds(command: str, cwd: Path, pattern: str, home: Path, folder: str = "") -> bool:
    """`command`, run in `cwd`, holds `pattern`'s command anywhere in its line, in `folder`
    (or any folder a `cd` of the line leads to): read as a deny rule for that folder reads
    it (agent/hooks.py: a hook before `git commit *`)."""
    rule = CommandRule(pattern=pattern, effect="deny", folder=folder)
    return bool(_denied(command, _split(command), cwd, [rule], home))


def _widest(offers: Sequence[tuple[str, Path]]) -> list[tuple[str, Path]]:
    """Without the patterns another one for the same folder covers (`touch *` covers
    `touch a *` and `touch a`); an exact pattern covers nothing but itself."""
    words = {pattern: (_lex(pattern) or [[]])[0] for pattern, _ in offers}

    def covers(q: str, p: str) -> bool:
        wide, narrow = words[q], words[p]
        if q == p or not wide or wide[-1] != ANY:
            return False
        return _fits(wide, narrow[:-1] if narrow and narrow[-1] == ANY else narrow)

    return [(p, w) for p, w in offers if not any(v == w and covers(q, p) for q, v in offers)]


def suggestion(words: Sequence[str]) -> str | None:
    """The rule offered for one simple command, never wider than the command's own code:
    `prog *` for a program whose words only choose what it looks at (`pytest *`, `ls *`),
    `tool sub *` for one with subcommands (`git status *`, `npm run build *`), the script
    for a runner (`python3 report.py *`), else the exact command (`rm build`). None for a
    program that runs anything (`sudo`, `time`, `bash -c`)."""
    if not words:
        return None
    name = program(words[0])
    rest = list(words[1:])
    if name in NEVER_SUGGESTED or _GLOB.search(words[0]):
        return None
    if name in CODE_IN_WORDS:
        return _pattern(words)
    if _RUNNER.match(name):
        return _runner_rule(words, name)
    if rest and _option(rest[0]):
        # Options before what may be a subcommand (`git -C x status`: `git *` would allow
        # `git -c alias.x=!cmd x`).
        return _pattern([words[0], ANY]) if name in WIDE else _pattern(words)
    if name in WIDE:
        return _pattern([words[0], ANY])
    if name in SUBCOMMANDS and rest and _NAME.match(rest[0]) and "." not in rest[0]:
        kept = [words[0], rest[0]]
        if name in _RUN_NAMES and rest[0] == "run" and len(rest) > 1 and _NAME.match(rest[1]):
            kept.append(rest[1])
        return _pattern([*kept, ANY])
    return _pattern(words)


def _runner_rule(words: Sequence[str], name: str) -> str | None:
    rest = list(words[1:])
    if not rest:
        return None  # `node` alone: `node *` would allow node -e
    first = rest[0]
    if _option(first):
        if first == "-m" and len(rest) > 1 and _NAME.match(rest[1]):
            return _pattern([words[0], "-m", rest[1], ANY])  # python3 -m pytest
        return None  # bash -c '...', node -e '...', cmd /c: the code is in the words
    if name in _LAUNCHERS or first in _RUN_WORDS:
        prefix = [words[0]] if name in _LAUNCHERS else [words[0], first]
        inner = rest if name in _LAUNCHERS else rest[1:]
        if not inner:
            return _pattern(prefix)  # `cargo run`: exactly that
        if not _option(inner[0]) and ("." in inner[0] or "/" in inner[0] or "\\" in inner[0]):
            return _pattern([*prefix, inner[0], ANY])  # a script: go run main.go *
        sub = suggestion(inner)  # `uv run python x.py`: what runs is judged the same way
        sub_words = _lex(sub) if sub is not None else None
        return _pattern([*prefix, *sub_words[0]]) if sub_words else None
    return _pattern([words[0], first, ANY])  # the script, or a subcommand: cargo test *


def program(word: str) -> str:
    """A command's program as rules compare it: `/bin/rm`, `RM.EXE` -> `rm` (on Windows
    `npm.cmd` -> `npm` too)."""
    name = re.split(r"[\\/]", word)[-1].lower()
    for ending in (".exe",) if _POSIX else (".exe", ".cmd", ".bat", ".com"):
        if name.endswith(ending):
            return name[: -len(ending)]
    return name


def _option(word: str) -> bool:
    return word.startswith("-") or (not _POSIX and word.startswith("/"))


def _pattern(words: Sequence[str]) -> str | None:
    """`words` as a pattern that reads back as the same words, or None."""
    text = " ".join(_quoted(word) for word in words)
    if pattern_error(text) is not None or _lex(text) != [list(words)]:
        return None
    return text


def _quoted(word: str) -> str:
    plain = r"[A-Za-z0-9_./:@+=,-]+" if _POSIX else r"[A-Za-z0-9_./:@+=,\\-]+"
    if word == ANY or re.fullmatch(plain, word):
        return word
    return "'" + word.replace("'", "'\\''") + "'" if _POSIX else f'"{word}"'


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


def _forbids(pattern: Sequence[str], words: Sequence[str]) -> bool:
    """A deny pattern matches `words` when the program is the same, however it is named
    (`/bin/rm`; a pattern in the name, `r[m]`, may be it), and its other words come in
    that order, options or not between them (`git -C . push` is `git push *`)."""
    if not pattern or not words:
        return False
    named, wanted_name = program(words[0]), program(pattern[0])
    if named != wanted_name and not (_GLOB.search(named) and fnmatch.fnmatchcase(wanted_name, named)):
        return False
    if pattern[-1] != ANY:
        return list(pattern[1:]) == list(words[1:])
    rest = iter(words[1:])
    return all(any(word == need for word in rest) for need in pattern[1:-1])


def _in_scope(rule: CommandRule, where: Path) -> bool:
    if not rule.folder:
        return True
    folder = Path(rule.folder)
    return where == folder or folder in where.parents


def _denied(
    command: str,
    split: list[tuple[list[str], str]] | None,
    cwd: Path,
    rules: Sequence[CommandRule],
    home: Path,
) -> str | None:
    """The deny rule any part of the command matches. Read as the shell would when it can;
    else word by word between operators: a line the app cannot read is still refused by
    the words it plainly holds (`echo $X; rm -rf build`). A folder rule counts in every
    folder a `cd` of the line may lead to."""
    if not any(rule.effect == "deny" for rule in rules):
        return None
    if split is not None:
        lines = [words for words, _ in split]
    else:
        lines = [[_plain(word) for word in piece.split()] for piece in _SEPARATORS.split(command)]
    places = [cwd]
    pieces: list[list[str]] = []
    for words in lines:
        if not words:
            continue
        if words[0] == "cd":
            moved = _cd(words, places[-1], home)
            if moved is not None:
                places.append(moved)
        else:
            pieces.append(words)
    for words in pieces:
        for candidate in _commands_in(words):
            for rule in rules:
                if rule.effect != "deny" or not any(_in_scope(rule, place) for place in places):
                    continue
                pattern = _lex(rule.pattern.strip())
                head = pattern[0] if pattern is not None and len(pattern) == 1 else rule.pattern.split()
                if _forbids(head, candidate):
                    return rule.pattern
        code = _shell_code(words)
        if code is not None:
            for place in places:
                found = _denied(code, _split(code), place, rules, home)
                if found:
                    return found
    return None


def _plain(word: str) -> str:
    """A word of a line the app cannot read, without its quotes and escapes (`"r"m` -> rm)."""
    return re.sub(r"[\"'\\]|^\$", "", word)


def _commands_in(words: Sequence[str]) -> list[list[str]]:
    """The command `words` run, and past a wrapper every command it may run (`sudo -u x rm`:
    each word after it may be the program)."""
    words = list(words)
    while words and _ASSIGNMENT.match(words[0]):
        words = words[1:]  # FOO=1 rm -rf x: the command is rm
    if not words:
        return []
    found = [words]
    if program(words[0]) in WRAPPERS:
        for at in range(1, len(words)):
            if not words[at].startswith("-") and not _ASSIGNMENT.match(words[at]):
                found.append(words[at:])
    return found


def shell_code(words: Sequence[str]) -> str | None:
    """The code a shell is given (`bash -lc 'rm -rf x'`), for a reader of what a command runs."""
    return _shell_code(words)


def _shell_code(words: Sequence[str]) -> str | None:
    """The code a shell is given (`bash -lc 'rm -rf x'`, `cmd /c del x`, `pwsh -c ...`)."""
    for at, word in enumerate(words):
        name = program(word)
        for index in range(at + 1, len(words)):
            flag = words[index]
            if name in _SHELLS and re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", flag):
                return words[index + 1] if index + 1 < len(words) else None
            if (name == "cmd" and flag.lower() in ("/c", "/k")) or (
                name in ("pwsh", "powershell") and flag.lower() in ("-c", "-command")
            ):
                return " ".join(words[index + 1 :]) or None
    return None


def _forbidden(pattern: str, where: Path, rules: Sequence[CommandRule], home: Path) -> bool:
    """A deny rule covers what `pattern` would allow: it is never offered (`git push *`
    against the user's exact `git push`)."""
    words = [w for w in (_lex(pattern) or [[]])[0] if w != ANY]
    return bool(words) and _denied(pattern, [(words, "")], where, rules, home) is not None


def _cd(words: Sequence[str], where: Path, home: Path) -> Path | None:
    """Where `cd` goes, or None when the app cannot tell: `cd -`, `cd a b`, a folder that is
    not there (the next command would run where it was), on Windows a bare `cd` (it goes
    nowhere) or another drive (cmd's cd does not change it)."""
    if len(words) == 1:
        return home if _POSIX else None
    if len(words) > 2 or words[1] == "-" or _GLOB.search(words[1]):
        return None
    target = _path(words[1], where, home)
    if target is None:
        return None
    target = target.resolve()
    if not target.is_dir() or (not _POSIX and target.drive.lower() != where.drive.lower()):
        return None
    return target


def _paths_ok(
    words: Sequence[str],
    where: Path,
    home: Path,
    reachable: Callable[[Path], bool],
    encloses: Callable[[Path], bool],
) -> bool:
    """No word names a place the model may not reach (a secret, Meitapo's data) or a folder
    that holds one (`grep -r key ~`), as it is written, as its pattern expands, or after
    `=` and `:` where the shell expands `~` too (`dd if=~/.ssh/id`, `X=a:~/.ssh`). Words that
    are not paths name nothing that exists there, and pass."""
    for word in words:
        values = [word]
        if "=" in word:
            values.append(word.split("=", 1)[1])
        values += re.findall(r"(?<=[=:])~[^:]*", word)
        for value in values:
            if value.startswith("~") and not (value == "~" or value.startswith("~/")):
                return False  # ~user: another user's home
            path = _path(value, where, home)
            if path is None:
                continue
            if not reachable(path) or encloses(path):
                return False
            if _GLOB.search(value):
                matches = glob.iglob(str(path), include_hidden=True)
                for count, match in enumerate(matches):
                    if count >= GLOB_LIMIT or not reachable(Path(match)) or encloses(Path(match)):
                        return False
    return True


def _path(word: str, where: Path, home: Path) -> Path | None:
    if not word:
        return None
    if word == "~" or word.startswith("~/"):
        return home / word[2:]
    return where / word  # an absolute word replaces `where`


def _lex(command: str) -> list[list[str]] | None:
    """The simple commands of a shell line, each as its words; None when the app cannot read
    the line (see `_split`)."""
    split = _split(command)
    return None if split is None else [words for words, _ in split]


def commands_in(command: str) -> list[list[str]] | None:
    """Every command a line runs, each as its words, past the wrappers (`sudo rm x` is both
    `sudo rm x` and `rm x`); None when the app cannot read the line."""
    lexed = _lex(command)
    if lexed is None:
        return None
    return [found for words in lexed for found in _commands_in(words)]


def pieces(command: str) -> list[list[str]]:
    """As `commands_in`; of a line the app cannot read, the words between its operators, without quotes and `$`. A text
    of several lines in it (a script it writes to a file) is no command of the line."""
    found = commands_in(command)
    if found is not None:
        return found
    command = _HERE_TEXT.sub(lambda text: text[3], command)
    command = _QUOTED_TEXT.sub(lambda text: "''" if "\n" in text[0] else text[0], command)
    plain = ([_plain(word) for word in piece.split()] for piece in _SEPARATORS.split(command))
    return [one for words in plain for one in _commands_in([word for word in words if word])]


def runs(command: str, programs: Collection[str]) -> bool:
    """The line runs one of these programs."""
    return any(program(words[0]) in programs for words in pieces(command))


def _split(command: str) -> list[tuple[list[str], str]] | None:
    """The simple commands of a shell line, each as its words after quoting is read and the
    operator after it (`&&`, `||`, `|`, `|&`, `&`, `;`, a line break; "" at the end); None
    when the line holds what the app does not read (expansions, subshells, file
    redirections, an open quote). `2>&1` and `>/dev/null` are dropped; a `#` comment ends
    a line."""
    if not _POSIX:
        if any(ch in command for ch in _CMD_UNREAD):
            return None
        command = command.replace("\\", "\x00")  # a path's separator: kept as written
    parts: list[tuple[list[str], str]] = []
    words: list[str] = []
    word: str | None = None  # None: no word started (an empty '' is a word)
    quote = ""
    i, n = 0, len(command)

    def end_word() -> None:
        nonlocal word
        if word is not None:
            words.append(word)
            word = None

    def end_part(operator: str) -> None:
        nonlocal words
        end_word()
        if words:
            parts.append((words, operator))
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
            pair = command[i : i + 2]
            operator = pair if pair in ("&&", "||", "|&", ";;") else ch
            end_part(operator)
            i += len(operator)
            continue
        elif ch in "$`(){}<":
            return None
        else:
            word = (word or "") + ch
        i += 1
    if quote:
        return None
    end_part("")
    if not _POSIX:
        parts = [([w.replace("\x00", "\\") for w in part], op) for part, op in parts]
    return parts


def _redirection(command: str, i: int) -> int | None:
    """Past an output redirection the app lets through (`2>&1`, `>&2`, `> /dev/null`,
    `&>/dev/null`); None for one that writes a file (`>&2file` writes `2file`)."""
    rest = command[i:]
    found = re.match(r"(?:&>>?|>>?)(?:&(?:[0-9]+|-)|\s*/dev/null)(?=[\s;&|)]|$)", rest)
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


def without_rule(rules: Sequence[CommandRule], pattern: str, folder: str) -> tuple[CommandRule, ...]:
    return tuple(rule for rule in rules if (rule.pattern, rule.folder) != (pattern.strip(), folder))
