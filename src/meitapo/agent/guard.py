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
    sub = _subcommand(name, args)
    risks: list[str] = []
    if (
        name in _DELETE
        or name.startswith("mkfs")
        or (name == "find" and "-delete" in args)
        or (name == "git" and _loses_work(sub, args))
    ):
        risks.append(DELETES)
    if name in _REWRITE and _recursive(args):
        risks.append(REWRITES)
    if name in _SEND or (name == "git" and sub == "push") or (name, sub) in _PUBLISH:
        risks.append(SENDS)
    if name in _ELEVATE:
        risks.append(ELEVATES)
    if name in _INSTALL or (name == "npm" and sub == "install" and ("-g" in args or "--global" in args)):
        risks.append(INSTALLS)
    if name in _STOP:
        risks.append(STOPS)
    return risks


def _loses_work(sub: str, args: Sequence[str]) -> bool:
    """A git command that throws away work that is not committed (or a whole branch)."""
    rest = [word for word in args if word != sub]
    if sub == "clean":
        return True
    if sub == "reset":
        return "--hard" in args
    if sub == "checkout":  # `checkout main` moves; `checkout -- file` and `checkout .` overwrite files
        return "--" in args or "." in args
    if sub == "restore":  # `restore --staged` only unstages
        return "--staged" not in args or "--worktree" in args
    if sub == "stash":
        return bool(rest) and rest[0] in {"drop", "clear"}
    if sub == "branch":
        return "-D" in args or ("--delete" in args and "--force" in args)
    return False


def _recursive(args: Sequence[str]) -> bool:
    """`-R`, `-Rv`, `-fR`, `--recursive`: the option that makes chmod and chown reach a tree."""
    return any(a == "--recursive" or (a.startswith("-") and not a.startswith("--") and "R" in a) for a in args)


def _subcommand(name: str, args: Sequence[str]) -> str:
    """The first word that is not an option: `push` in `git -C repo push`."""
    skip = False
    for word in args:
        if skip:
            skip = False
        elif name == "git" and word in _GIT_VALUE_OPTIONS:
            skip = True
        elif not word.startswith("-"):
            return word
    return ""
