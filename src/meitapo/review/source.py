"""What to review: the changes in a git repository, read with git itself.

    working   everything not committed yet (staged, unstaged, new files)
    branch    the current branch against a base branch (default: main/master)
    commit    one commit (default: the last one)
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from meitapo.errors import Refusal

Mode = Literal["working", "branch", "commit"]
MAX_NEW_FILE_BYTES = 200_000


class SourceError(Refusal):
    pass


class Target(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: Mode = "working"
    base: str | None = None  # branch to compare with, or the commit to review


def _runs_nothing(repo: Path) -> dict[str, str]:
    """The environment for git to read `repo`'s changes without running anything the repository names. One that
    came with its .git (an archive, a shared folder) can name a file watcher and filters in its config, and git
    runs them while it compares files. The user's own filters (git lfs) stay: only the repository's are off."""
    listed = subprocess.run(
        ["git", "-C", str(repo), "config", "--show-scope", "--name-only", "-z", "--get-regexp", r"^filter\."],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False,
    ).stdout.split("\0")  # fmt: skip
    theirs = {key.rsplit(".", 1)[0] for scope, key in zip(listed[::2], listed[1::2], strict=False) if scope in ("local", "worktree")}
    off = [("core.fsmonitor", "false")]
    for name in sorted(theirs):  # an empty program is none; the names go in the environment: they may hold "="
        off += [(f"{name}.clean", ""), (f"{name}.smudge", ""), (f"{name}.process", ""), (f"{name}.required", "false")]
    env = dict(os.environ)
    first = int(env.get("GIT_CONFIG_COUNT") or 0)
    env["GIT_CONFIG_COUNT"] = str(first + len(off))
    for n, (key, value) in enumerate(off, first):
        env[f"GIT_CONFIG_KEY_{n}"], env[f"GIT_CONFIG_VALUE_{n}"] = key, value
    return env


def _git(repo: Path, *args: str, ok_codes: tuple[int, ...] = (0,)) -> str:
    try:
        result = subprocess.run(
            # Names as they are (not octal-escaped), read as UTF-8 on every system, with
            # the a/ and b/ prefixes the diff parser reads, whatever the user's config says.
            ["git", "-c", "core.quotePath=false", "-c", "diff.noprefix=false", "-c", "diff.mnemonicPrefix=false",
             "-C", str(repo), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False,
            env=_runs_nothing(repo),
        )  # fmt: skip
    except FileNotFoundError:
        raise SourceError("git is not installed", "review.no_git") from None
    if result.returncode not in ok_codes:
        message = result.stderr.strip() or f"git {args[0]} failed"
        raise SourceError(message, "review.git_failed", message=message)
    return result.stdout


def repo_root(path: Path) -> Path:
    try:
        return Path(_git(path, "rev-parse", "--show-toplevel").strip()).resolve()
    except SourceError:
        raise SourceError(f"{path} is not inside a git repository", "review.not_repo", path=path) from None


def default_base(repo: Path) -> str:
    for name in ("main", "master"):
        if _git(repo, "rev-parse", "--verify", "--quiet", name, ok_codes=(0, 1)).strip():
            return name
    raise SourceError("no main or master branch; name the base branch", "review.no_base")


def diff_text(repo: Path, target: Target) -> str:
    """The unified diff for the target, new untracked files included for 'working'."""
    if target.base and target.base.strip().startswith("-"):
        # git would read it as an option (`--output=FILE` writes a file).
        raise SourceError(f"{target.base} is not a branch or commit", "review.bad_base", base=target.base)
    common = ("--no-color", "--no-ext-diff", "--no-textconv", "-M", "--unified=3")  # no program of the repository's
    if target.mode == "commit":
        # Nor a signature check: log.showSignature runs gpg.program.
        return _git(repo, "show", "--format=", "--no-show-signature", *common, target.base or "HEAD")
    if target.mode == "branch":
        base = target.base or default_base(repo)
        return _git(repo, "diff", *common, f"{base}...HEAD")
    has_head = bool(_git(repo, "rev-parse", "--verify", "--quiet", "HEAD", ok_codes=(0, 1)).strip())
    text = _git(repo, "diff", *common, "HEAD") if has_head else _git(repo, "diff", *common, "--cached")
    for name in _git(repo, "ls-files", "--others", "--exclude-standard", "-z").split("\0"):
        if not name:
            continue
        file = repo / name
        if file.is_file() and file.stat().st_size <= MAX_NEW_FILE_BYTES:
            # git prints a new-file diff for /dev/null -> file and exits 1 ("they differ")
            text += _git(repo, "diff", *common, "--no-index", "--", "/dev/null", name, ok_codes=(0, 1))
    return text
