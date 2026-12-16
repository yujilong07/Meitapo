"""git as Meitapo reads a repository with it: nothing the repository names is run (decision 109), and nothing
of it is changed."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

TIMEOUT = 60.0
# Names as they are (not octal-escaped), with the a/ and b/ prefixes the diff parser reads and no signature
# check (it runs gpg.program), whatever the user's or the repository's config says.
_CONFIG = (
    "-c", "core.quotePath=false", "-c", "diff.noprefix=false", "-c", "diff.mnemonicPrefix=false",
    "-c", "log.showSignature=false",
)  # fmt: skip


def run(repo: Path, args: Sequence[str], timeout: float = TIMEOUT) -> subprocess.CompletedProcess[str]:
    """git in `repo` with `args`, read as UTF-8 on every system. OSError when git is not installed."""
    return subprocess.run(
        ["git", *_CONFIG, "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=timeout, check=False, stdin=subprocess.DEVNULL, env=_environment(repo),
    )  # fmt: skip


def _environment(repo: Path) -> dict[str, str]:
    """The environment for git to read `repo` without running anything it names. A repository that came with its
    .git (an archive, a shared folder) can name a file watcher and filters in its config, and git runs them
    while it compares files. The user's own filters (git lfs) stay: only the repository's are off."""
    listed = subprocess.run(
        ["git", "-C", str(repo), "config", "--show-scope", "--name-only", "-z", "--get-regexp", r"^filter\."],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT, check=False,
        stdin=subprocess.DEVNULL,
    ).stdout.split("\0")  # fmt: skip
    pairs = zip(listed[::2], listed[1::2], strict=False)  # scope, key; the last part is empty
    theirs = {key.rsplit(".", 1)[0] for scope, key in pairs if scope in ("local", "worktree")}
    off = [("core.fsmonitor", "false")]
    for name in sorted(theirs):  # an empty program is none; the names go in the environment: they may hold "="
        off += [(f"{name}.clean", ""), (f"{name}.smudge", ""), (f"{name}.process", ""), (f"{name}.required", "false")]
    env = dict(os.environ)
    env["GIT_OPTIONAL_LOCKS"] = "0"  # a look never takes the index from the user's editor
    first = int(env.get("GIT_CONFIG_COUNT") or 0)
    env["GIT_CONFIG_COUNT"] = str(first + len(off))
    for n, (key, value) in enumerate(off, first):
        env[f"GIT_CONFIG_KEY_{n}"], env[f"GIT_CONFIG_VALUE_{n}"] = key, value
    return env
