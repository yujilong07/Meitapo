"""The guard: what a command may do that the user should see before it runs (decision 94).

A rule of the user's allows a command in advance: `rm *` would let `rm -rf ~` run unasked.
The guard reads the words of every command a line runs, wrappers included (`xargs rm`,
`sudo …`), and names the risks they show. A command with a risk is asked every time,
whatever the rules say, with the risks on its card, and no rule is offered for it.

It reads words only. A model that reads the command as well is the next step (the planner's
guard role, when a model fits alongside). The sandbox (agent/sandbox.py) limits what a
command can touch; the guard decides whether the user is asked first.

A write to a file that runs code by itself (a git hook, a CI workflow: `Policy.runs_code`) is
asked even in a folder the user set to "auto"; its card carries the `runs_code` risk.

A risk is a code the interface translates (`guard.<code>`); the English is nowhere.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence

from meitapo.agent import permissions

DELETES = "deletes"  # removes or overwrites files, or work that is not committed
SENDS = "sends"  # sends data out: the internet, a remote host, GitHub, a package registry
ELEVATES = "elevates"  # runs with more rights than the user's account
INSTALLS = "installs"  # installs software for the whole system (or globally)
STOPS = "stops"  # stops programs, or the machine
REWRITES = "rewrites"  # changes the owner or the rights of a whole tree of files
RUNS_CODE = "runs_code"  # a file change (not a command): the file runs code on a commit, a push, a CI run

_DELETE = {"rm", "rmdir", "unlink", "shred", "dd", "truncate", "wipefs", "fdisk", "parted"}  # dd: of=/dev/sda
_REWRITE = {"chmod", "chown", "chgrp"}  # only with -R: one file is an ordinary edit
_SEND = {"curl", "wget", "ssh", "scp", "sftp", "rsync", "nc", "ncat", "netcat", "telnet", "ftp", "gh"}
_PUBLISH = {
    ("npm", "publish"), ("pnpm", "publish"), ("yarn", "publish"), ("cargo", "publish"), ("gem", "push"),
    ("docker", "push"), ("twine", "upload"),
}  # fmt: skip
_ELEVATE = {"sudo", "doas", "su", "pkexec"}
_INSTALL = {"apt", "apt-get", "dnf", "yum", "zypper", "pacman", "apk", "brew", "snap", "flatpak"}
_STOP = {"kill", "killall", "pkill", "xkill", "shutdown", "reboot", "poweroff", "halt"}
_GIT_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree"}  # git's options that take the next word
_ADD = {"install", "i", "add"}  # npm and pnpm: the words that add a package
_FIND_RUNS = {"-exec", "-execdir", "-ok", "-okdir"}  # find: what follows is a command, up to `;` or `+`


def assess(command: str) -> tuple[str, ...]:
    """The risks in a command line, each once, in the order found. () when none; also () when
    the app cannot read the line, which the rules then ask about (`permissions.judge`)."""
    found: list[str] = []
    for words in permissions.commands_in(command) or []:
        for risk in _risks(words):
            if risk not in found:
                found.append(risk)
    return tuple(found)


def _risks(words: Sequence[str]) -> list[str]:
    name = permissions.program(words[0])
    args = list(words[1:])
    sub, rest = _subcommand(name, args)
    risks: list[str] = _inner_risks(name, words, args)
    if (
        name in _DELETE
        or name.startswith("mkfs")
        or (name == "find" and "-delete" in args)
        or (name == "git" and _loses_work(sub, rest))
    ):
        risks.append(DELETES)
    if name in _REWRITE and _recursive(args):
        risks.append(REWRITES)
    if name in _SEND or (name == "git" and sub == "push") or (name, sub) in _PUBLISH:
        risks.append(SENDS)
    if name in _ELEVATE:
        risks.append(ELEVATES)
    if name in _INSTALL or _installs_globally(name, sub, args):
        risks.append(INSTALLS)
    if name in _STOP:
        risks.append(STOPS)
    return list(dict.fromkeys(risks))  # each once


def _inner_risks(name: str, words: Sequence[str], args: Sequence[str]) -> list[str]:
    """The risks of a command that is given another command: the code of `bash -c '…'`, of
    `eval`, and what `find` runs with `-exec`. (The rules ask about such a line in any case:
    this puts the risk on the card and keeps a rule from being offered for it.)"""
    code = permissions.shell_code(words)
    if name == "eval":
        code = " ".join(args)
    risks = list(assess(code)) if code else []
    if name == "find":
        for at, word in enumerate(args):
            if word in _FIND_RUNS:
                inner = list(itertools.takewhile(lambda w: w not in (";", "+"), args[at + 1 :]))
                if inner:
                    risks += _risks(inner)
    return risks


def _installs_globally(name: str, sub: str, args: Sequence[str]) -> bool:
    """`npm install -g`, `npm i --global`, `pnpm add -g`, `yarn global add`: software for the whole machine."""
    if name == "yarn":
        return sub == "global"
    return name in ("npm", "pnpm") and sub in _ADD and ("-g" in args or "--global" in args)


def _loses_work(sub: str, rest: Sequence[str]) -> bool:
    """A git command that throws away work that is not committed (or a whole branch). `rest` is
    what follows the subcommand."""
    if sub == "clean":
        return True
    if sub == "reset":
        return "--hard" in rest
    if sub in ("checkout", "switch") and any(word in rest for word in ("-f", "--force", "--discard-changes")):
        return True
    if sub == "checkout":  # `checkout main` moves; `checkout -- file`, `checkout .`, `checkout main file` overwrite files
        places = [word for word in rest if not word.startswith("-")]
        new_branch = any(word in rest for word in ("-b", "-B", "--orphan"))
        return "--" in rest or "." in rest or (len(places) >= 2 and not new_branch)
    if sub == "restore":  # `restore --staged` only unstages
        return "--staged" not in rest or "--worktree" in rest
    if sub == "stash":
        return bool(rest) and rest[0] in {"drop", "clear"}
    if sub == "branch":
        return "-D" in rest or ("--delete" in rest and "--force" in rest)
    return False


def _recursive(args: Sequence[str]) -> bool:
    """`-R`, `-Rv`, `-fR`, `--recursive`: the option that makes chmod and chown reach a tree."""
    return any(a == "--recursive" or (a.startswith("-") and not a.startswith("--") and "R" in a) for a in args)


def _subcommand(name: str, args: Sequence[str]) -> tuple[str, list[str]]:
    """The first word that is not an option (`push` in `git -C repo push`) and the words after it."""
    skip = False
    for at, word in enumerate(args):
        if skip:
            skip = False
        elif name == "git" and word in _GIT_VALUE_OPTIONS:
            skip = True
        elif not word.startswith("-"):
            return word, list(args[at + 1 :])
    return "", []
