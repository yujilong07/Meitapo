"""git as Meitapo reads a repository with it: nothing the repository names is run (decision 109), nothing
of it is changed and no other folder is read.

A repository that came with its .git (an archive, a shared folder) can name programs in its config, and git
runs them while it only looks: a file watcher, filters, hooks, and the program that fetches an object a
partial clone lacks. It can also say its files lie elsewhere (core.worktree)."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

TIMEOUT = 60.0
# Names as they are (not octal-escaped), with the a/ and b/ prefixes the diff parser reads and no signature
# check (it runs gpg.program), whatever the user's or the repository's config says. No file watcher, no hooks
# (git diff refreshes the index, which calls one), and a submodule is never looked into.
_CONFIG = (
    "core.quotePath=false", "diff.noprefix=false", "diff.mnemonicPrefix=false", "log.showSignature=false",
    "core.fsmonitor=", f"core.hooksPath={os.devnull}", "status.submoduleSummary=false", "diff.submodule=short",
)  # fmt: skip
# Inside a submodule git would run its filters, which this repository's config does not name.
_LOOKS_AT_FILES = ("status", "diff")


class Reader:
    """git in the repository `folder` is in, made ready once for the commands of one look. Every command runs
    at the repository's top folder."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.root = _top(folder)
        self._prepared: tuple[list[str], dict[str, str]] | None = None
        self._refused = "" if self.root else "fatal: not a git repository"

    def run(self, args: Sequence[str], timeout: float = TIMEOUT) -> subprocess.CompletedProcess[str]:
        """OSError when git is not installed. A folder that is not read answers as git does: exit code 128."""
        if not self._refused and self._prepared is None:
            self._prepare()
        if self._refused or self._prepared is None:
            return subprocess.CompletedProcess(["git", *args], 128, "", self._refused)
        command, env = self._prepared
        if args[0] in _LOOKS_AT_FILES:
            args = [args[0], "--ignore-submodules=dirty", *args[1:]]
        return _call([*command, *args], env, timeout)

    def _prepare(self) -> None:
        env = dict(os.environ)
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
            env.pop(name, None)
        env["GIT_OPTIONAL_LOCKS"] = "0"  # a look never takes the index from the user's editor
        env["GIT_NO_LAZY_FETCH"] = "1"  # fetching runs what the repository's remote says;
        env["GIT_ALLOW_PROTOCOL"] = ""  # git before 2.45 heeds only this one
        at = ["git", f"--work-tree={self.root}", "-C", str(self.root)]
        filters = _filters(at, env)
        if filters is None or any("=" in name for name in filters):  # "-c" cannot name it
            self._refused = "fatal: the repository's filters cannot be turned off, so it is not read"
            return
        off = list(_CONFIG)
        for name in sorted(filters):  # an empty program is none
            off += [f"{name}.clean=", f"{name}.smudge=", f"{name}.process=", f"{name}.required=false"]
        self._prepared = (["git", *(part for setting in off for part in ("-c", setting)), *at[1:]], env)


def run(repo: Path, args: Sequence[str], timeout: float = TIMEOUT) -> subprocess.CompletedProcess[str]:
    """One command; see Reader."""
    return Reader(repo).run(args, timeout)


def _call(command: list[str], env: dict[str, str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        check=False, stdin=subprocess.DEVNULL, env=env,
    )  # fmt: skip


def _top(folder: Path) -> Path | None:
    """The folder that holds the .git `folder` belongs to. git is told this is the work tree, whatever the
    config says; a bare repository has none and is not read."""
    here = folder.resolve()
    return next((p for p in (here, *here.parents) if (p / ".git" / "HEAD").exists() or (p / ".git").is_file()), None)


def _filters(git: list[str], env: dict[str, str]) -> set[str] | None:
    """The filters the repository's own config names (the user's, such as git lfs, stay); None when they
    cannot be listed."""
    listing = ["config", "--name-only", "-z"]
    listed = _call([*git, *listing, "--show-scope", "--get-regexp", r"^filter\."], env, TIMEOUT)
    if listed.returncode in (0, 1):  # 1: none
        parts = listed.stdout.split("\0")
        keys = [key for scope, key in zip(parts[::2], parts[1::2], strict=False) if scope in ("local", "worktree")]
    else:  # git before 2.26 does not say whose they are: all of them are turned off
        listed = _call([*git, *listing, "--get-regexp", r"^filter\."], env, TIMEOUT)
        if listed.returncode not in (0, 1):
            return None
        keys = listed.stdout.split("\0")
    return {key.rsplit(".", 1)[0] for key in keys if key}
