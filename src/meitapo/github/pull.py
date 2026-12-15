"""The git side of a pull request (decision 98): what changed in a project's folder, a branch made
from it, one commit of the files the user chose, and the push.

Every call goes through a runner (argv and stdin in, the finished process out), as in `cli.py`:
tests use real git in a scratch repository, and the parsers are tested without git. git is
started without a shell, with prompts off (a password or passphrase prompt would wait for a
terminal that is not there), and paths are literal (`--literal-pathspecs`: a file named `*` or
`:(top)x` is that file, never a pattern).

The checkout is the user's. The work is committed on a new branch made from where they are, which
stays checked out, so the base branch is not touched and, once the pull request is merged, the user
switches back and pulls. Until the commit exists every step can be undone, and is (the branch is
removed, the user is back where they were, the files are as they were); after it nothing is
deleted or switched, because the commit would be the only copy. A failed push leaves the commit on
its branch and says so; the same request made again carries on from there (`resume`).

Errors the user sees are Refusals with codes the interface translates.
"""

from __future__ import annotations

import fnmatch
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal

from meitapo.errors import Refusal
from meitapo.github.cli import DETAIL_LENGTH, Runner

GIT_TIMEOUT = 30.0
PUSH_TIMEOUT = 120.0
BRANCH_PREFIX = "meitapo/"
BRANCH_LENGTH = 100
DIFF_LENGTH = 6000  # characters of the diff the model reads to describe the change
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*$")
# Files that hold a secret: never committed by the app, listed with the reason. (`.env.example` and its
# like are the shape of a secret file, not a secret.)
_SECRET_NAMES = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.keystore", "id_rsa*", "id_dsa*", "id_ecdsa*",
    "id_ed25519*", ".npmrc", ".pypirc", ".netrc", ".git-credentials", "credentials", "credentials.*",
    "secrets.*", "*.secret", "*.secrets",
)  # fmt: skip
_NOT_SECRET = (".env.example", ".env.sample", ".env.template", ".env.dist", "*.pub", "*.pem.pub")

State = Literal["new", "modified", "deleted"]


@dataclass(frozen=True)
class Changed:
    path: str  # relative to the repository's top folder, with `/`
    state: State
    secret: bool  # looks like a secret: not committed by the app


@dataclass(frozen=True)
class Committed:
    branch: str
    commit: str  # the new commit's id
    previous: str  # the branch the user was on ("" when detached): where they can return


def is_secret(path: str) -> bool:
    """The file's name is one that holds a secret (a key, a token, a login)."""
    name = PurePosixPath(path).name
    if any(fnmatch.fnmatchcase(name, pattern) for pattern in _NOT_SECRET):
        return False
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in _SECRET_NAMES)


def check_branch(name: str) -> str:
    """The branch name as git can keep it, or a refusal. Stricter than git: letters, digits, `.`,
    `_`, `-` and `/` between parts, never a part that starts with `.` or `-`, never `..`."""
    name = name.strip()
    bad = (
        not name
        or len(name) > BRANCH_LENGTH
        or not _BRANCH.match(name)
        or ".." in name
        or name.endswith((".", ".lock"))
        or any(part.endswith(".lock") for part in name.split("/"))
    )
    if bad:
        raise Refusal("the branch name is not one git can keep", "github.bad_branch")
    return name


def slug(title: str, taken: Sequence[str] = ()) -> str:
    """A branch name for the title: `meitapo/fix-the-cart`, numbered when `taken` has it."""
    words = re.sub(r"[^a-z0-9]+", "-", title.lower().encode("ascii", "ignore").decode()).strip("-")
    base = BRANCH_PREFIX + (words[:40].strip("-") or "changes")
    name, number = base, 1
    while name in taken:
        number += 1
        name = f"{base}-{number}"
    return name


# -- reading the repository --------------------------------------------------------------------


def top_of(folder: Path, runner: Runner) -> Path:
    """The repository's top folder for the project's folder; a refusal when it is not in one."""
    done = _git(folder, ["rev-parse", "--show-toplevel"], runner)
    if done.returncode != 0 or not done.stdout.strip():
        raise Refusal("the project's folder is not in a git repository", "github.not_repo")
    return Path(done.stdout.strip()).resolve()


def current_branch(folder: Path, runner: Runner) -> str:
    """The branch checked out, "" when HEAD is detached."""
    done = _git(folder, ["symbolic-ref", "--short", "-q", "HEAD"], runner)
    return done.stdout.strip() if done.returncode == 0 else ""


def has_commit(folder: Path, runner: Runner) -> bool:
    return _git(folder, ["rev-parse", "--verify", "-q", "HEAD"], runner).returncode == 0


def branches(folder: Path, runner: Runner) -> list[str]:
    """The local branches (to number a suggested name past the ones that are taken)."""
    done = _git(folder, ["for-each-ref", "--format=%(refname:short)", "refs/heads"], runner)
    return done.stdout.split() if done.returncode == 0 else []


def default_base(folder: Path, runner: Runner) -> str:
    """The branch a pull request goes to unless the user says otherwise: the remote's default
    branch as git knows it (`origin/HEAD`), else `main` or `master` where one is on the remote."""
    done = _git(folder, ["symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD"], runner)
    if done.returncode == 0 and done.stdout.strip().startswith("origin/"):
        return done.stdout.strip().removeprefix("origin/")
    for name in ("main", "master"):
        if _git(folder, ["rev-parse", "--verify", "-q", f"refs/remotes/origin/{name}"], runner).returncode == 0:
            return name
    return "main"


def ahead(folder: Path, base: str, runner: Runner) -> int | None:
    """How many commits HEAD has that `origin/<base>` has not; None when git cannot say (the base
    is not fetched)."""
    done = _git(folder, ["rev-list", "--count", f"refs/remotes/origin/{base}..HEAD"], runner)
    try:
        return int(done.stdout.strip()) if done.returncode == 0 else None
    except ValueError:
        return None


def changed_files(folder: Path, runner: Runner) -> list[Changed]:
    """What differs from HEAD inside the project's folder: new, modified and deleted files, one entry
    each (a rename is a deleted and a new file). A merge that is not finished is a refusal."""
    top = top_of(folder, runner)
    done = _git(folder, ["status", "--porcelain=v1", "-z", "--untracked-files=all"], runner)
    if done.returncode != 0:
        raise _failed("git status", done)
    found: dict[str, Changed] = {}
    inside = folder.resolve()
    fields = done.stdout.split("\0")
    index = 0
    while index < len(fields):
        entry = fields[index]
        index += 1
        if len(entry) < 4:
            continue
        code, path = entry[:2], entry[3:]
        old = ""
        if "R" in code or "C" in code:  # the next field is where it came from
            old, index = (fields[index] if index < len(fields) else ""), index + 1
        if "U" in code or code in ("AA", "DD"):
            raise Refusal("a merge is not finished in this folder", "github.unmerged")
        state: State = "new" if code == "??" or "A" in code or "R" in code or "C" in code else (
            "deleted" if "D" in code else "modified"
        )
        for name, kind in ((path, state), (old, "deleted")):
            if name and _within(top / name, inside):
                found[name] = Changed(path=name, state=kind, secret=is_secret(name))
    return sorted(found.values(), key=lambda c: c.path)


def diff_text(folder: Path, files: Sequence[str], runner: Runner, limit: int = DIFF_LENGTH) -> str:
    """The change as the model reads it to describe it: the diff of the tracked files against HEAD,
    and the names of the new ones, cut to `limit` characters."""
    if not files:
        return ""
    top = top_of(folder, runner)  # the paths are the repository's: git reads them from its top, not from the project's folder
    done = _git(top, ["diff", "HEAD", "--no-color", "--unified=2", "--", *files], runner)
    text = done.stdout if done.returncode == 0 else ""
    tracked = _git(top, ["ls-files", "--", *files], runner)
    listed = set(tracked.stdout.splitlines()) if tracked.returncode == 0 else set()
    new = [name for name in files if name not in listed]
    if new:
        text += "\nNew files:\n" + "\n".join(f"- {name}" for name in new)
    return text if len(text) <= limit else text[:limit] + "\n[...cut]"


def branch_diff(folder: Path, base: str, runner: Runner, limit: int = DIFF_LENGTH) -> str:
    """What the commits on this branch add to `origin/<base>` (for a pull request whose commit is made)."""
    done = _git(folder, ["diff", "--no-color", "--unified=2", f"refs/remotes/origin/{base}...HEAD"], runner)
    text = done.stdout if done.returncode == 0 else ""
    return text if len(text) <= limit else text[:limit] + "\n[...cut]"


# -- changing it -----------------------------------------------------------------------------


def check_identity(folder: Path, runner: Runner) -> None:
    """git knows who commits: without a name and an email it would refuse, after the branch is made."""
    for key in ("user.name", "user.email"):
        done = _git(folder, ["config", "--get", key], runner)
        if done.returncode != 0 or not done.stdout.strip():
            raise Refusal("git does not know who is committing (user.name and user.email)", "github.no_identity")


def open_branch(folder: Path, branch: str, files: Sequence[str], message: str, runner: Runner) -> Committed:
    """Make `branch` from where the user is, commit `files` on it, and stay on it. Undone, as far as
    the first commit, when a step fails; the files are never changed."""
    if _git(folder, ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], runner).returncode == 0:
        raise Refusal(f"a branch named {branch} already exists", "github.branch_exists", branch=branch)
    top = top_of(folder, runner)  # the files are named from the repository's top (see diff_text)
    previous = current_branch(folder, runner)
    start = _git(folder, ["rev-parse", "HEAD"], runner).stdout.strip()
    made = _git(top, ["switch", "-c", branch], runner)
    if made.returncode != 0:
        raise _failed("git switch", made)
    staged = _git(top, ["ls-files", "-s", "-z", "--", *files], runner).stdout  # what the index holds of them now
    for args, stdin, step in (
        (["add", "--", *files], "", "git add"),
        (["commit", "-q", "-F", "-", "--", *files], message, "git commit"),
    ):
        done = _git(top, args, runner, stdin=stdin)
        if done.returncode != 0:
            _undo(top, branch, previous, start, files, staged, runner)
            raise _failed(step, done)
    commit = _git(folder, ["rev-parse", "HEAD"], runner).stdout.strip()
    return Committed(branch=branch, commit=commit, previous=previous)


def head_of(folder: Path, branch: str, runner: Runner) -> str:
    """The commit `branch` points at: what was pushed, and what the user approved in the sheet."""
    done = _git(folder, ["rev-parse", "--verify", "-q", f"refs/heads/{branch}"], runner)
    commit = done.stdout.strip()
    if done.returncode != 0 or not commit:
        raise _failed("git rev-parse", done)
    return commit


def push(folder: Path, branch: str, runner: Runner) -> None:
    """Push the branch to `origin` and make it the branch's upstream. Never forced. The commit stays
    where it is when this fails (the refusal names the branch)."""
    done = _git(
        folder, ["push", "--set-upstream", "origin", f"refs/heads/{branch}:refs/heads/{branch}"], runner,
        timeout=PUSH_TIMEOUT,
    )  # fmt: skip
    if done.returncode != 0:
        said = _reason(done.stderr)
        raise Refusal(f"git could not push {branch}: {said}", "github.push_failed", detail=said, branch=branch)


def _undo(folder: Path, branch: str, previous: str, start: str, files: Sequence[str], staged: str, runner: Runner) -> None:
    """Back to where the user was, before a commit exists: the branch removed, and the files in the index as
    they were (what the user had staged of them is staged again, `staged` is `ls-files -s -z` from before)."""
    _git(folder, ["restore", "--staged", "--", *files], runner)
    if staged:
        _git(folder, ["update-index", "-z", "--index-info"], runner, stdin=staged)
    _git(folder, ["switch", previous] if previous else ["switch", "--detach", start], runner)
    _git(folder, ["branch", "-d", branch], runner)


def _git(
    folder: Path, args: Sequence[str], runner: Runner, stdin: str = "", timeout: float = GIT_TIMEOUT
) -> subprocess.CompletedProcess[str]:
    argv = ["git", "-C", str(folder), "--literal-pathspecs", *args]
    try:
        return runner(argv, stdin, timeout)
    except subprocess.TimeoutExpired as exc:
        raise Refusal(f"git did not finish: {' '.join(args[:1])}", "github.git_failed", detail="timed out") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refusal(f"git could not run: {exc}", "github.git_failed", detail=str(exc)[:DETAIL_LENGTH]) from exc


def _failed(step: str, done: subprocess.CompletedProcess[str]) -> Refusal:
    said = _reason(done.stderr) or _reason(done.stdout) or f"exit code {done.returncode}"
    return Refusal(f"{step} failed: {said}", "github.git_failed", detail=said)


_SAID = re.compile(r"^(?:fatal|error|remote): ")


def _reason(text: str) -> str:
    """What git said that tells why: its first `fatal:`, `error:` or `remote:` line (the last line of a
    failed push is often only "and the repository exists."); else the last line."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    said = next((line for line in lines if _SAID.match(line)), lines[-1] if lines else "")
    return said[:DETAIL_LENGTH]


def _within(path: Path, folder: Path) -> bool:
    try:
        path.resolve().relative_to(folder)
    except ValueError:
        return False
    return True
