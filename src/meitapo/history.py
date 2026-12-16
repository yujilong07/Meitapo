"""A repository's history as the window draws it: commits with their place in a graph, what each one changed,
and what is not committed yet. Read with gitread; nothing is changed."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from meitapo import gitread
from meitapo.errors import Refusal
from meitapo.github.pull import is_secret
from meitapo.review.diff import FileDiff, parse_diff
from meitapo.review.source import Target, diff_text

PAGE = 300  # commits read at a time
MOST = 5000
FILE_LINES = 2000  # lines of one file's diff the window is given
DIFF_LINES = 20_000  # and of all of them together
SEARCH_LENGTH = 200
_HASH = re.compile(r"[0-9a-f]{4,64}")


class HistoryError(Refusal):
    pass


class _Value(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Ref(_Value):
    kind: Literal["head", "branch", "remote", "tag"]  # head: HEAD itself, when no branch is checked out
    name: str
    current: bool = False  # the branch checked out


class Commit(_Value):
    hash: str
    parents: tuple[str, ...]
    author: str
    when: int  # seconds since 1970
    subject: str
    refs: tuple[Ref, ...] = ()
    lane: int = 0  # its column in the graph


class Edge(_Value):
    """A line from a commit down to one of its parents: it leaves the child's lane, runs down `lane` and
    enters the parent's. Rows are places in History.commits; no parent row: it lies beyond those listed."""

    child: int
    parent: int | None
    lane: int


class Branch(_Value):
    name: str
    current: bool


class History(_Value):
    commits: tuple[Commit, ...]
    edges: tuple[Edge, ...] = ()
    lanes: int = 0  # the graph's width; 0: no graph (a search leaves commits out, so lines would lie)
    more: bool = False
    branches: tuple[Branch, ...] = ()
    uncommitted: int = 0  # files changed and not committed


class FileChange(_Value):
    path: str
    old_path: str | None = None
    status: Literal["added", "modified", "deleted", "renamed"] = "modified"
    additions: int = 0
    deletions: int = 0
    binary: bool = False
    patch: str = ""
    truncated: bool = False  # the patch is not all of it
    secret: bool = False  # by its name: shown to the user, never given to the model


class Detail(_Value):
    hash: str  # "" for what is not committed yet
    parents: tuple[str, ...] = ()
    author: str = ""
    email: str = ""
    when: int = 0
    committer: str = ""  # only when another person or time than the author's
    committed: int = 0
    message: str = ""
    refs: tuple[Ref, ...] = ()
    files: tuple[FileChange, ...] = ()


def log(
    folder: Path, *, branch: str = "", search: str = "", author: str = "", path: str = "", limit: int = PAGE
) -> History:
    """The newest `limit` commits of every branch (or of `branch`), children before parents. `search` is in
    the message, `author` in the name or address, `path` a file or folder of the repository."""
    folder = _repository(folder)
    limit = max(1, min(limit, MOST))
    search, author, path = search.strip()[:SEARCH_LENGTH], author.strip()[:SEARCH_LENGTH], path.strip()
    args = [
        "--literal-pathspecs", "log", "--date-order", "--parents", "--decorate=full", "--no-color",
        f"--max-count={limit + 1}", "--format=%H%x00%P%x00%an%x00%at%x00%D%x00%s",
    ]  # fmt: skip
    if search or author:
        args += ["--regexp-ignore-case", "--fixed-strings"]
    if search:
        args.append(f"--grep={search}")  # joined: never read as an option of git's
    if author:
        args.append(f"--author={author}")
    branches = _branches(folder)
    if branch:
        if branch not in {b.name for b in branches}:
            raise HistoryError(f"no branch {branch}", "history.no_branch", branch=branch)
        args.append(f"refs/heads/{branch}")
    else:
        args += ["--branches", "--tags", "--remotes"]
        if _git(folder, "rev-parse", "--verify", "--quiet", "HEAD", ok_codes=(0, 1)).strip():
            args.append("HEAD")  # a detached HEAD is on no branch
        elif not branches:
            return History(commits=(), uncommitted=len(_status(folder)))  # nothing committed yet
    args.append("--")
    if path:
        args.append(path)
    listed = []
    for line in _git(folder, *args).splitlines():
        fields = line.split("\0")
        if len(fields) == 6:
            full, parents, name, when, refs, subject = fields
            listed.append(Commit(
                hash=full, parents=tuple(parents.split()), author=name, when=int(when or 0), subject=subject,
                refs=_refs(refs),
            ))  # fmt: skip
    more, commits = len(listed) > limit, listed[:limit]
    edges: tuple[Edge, ...] = ()
    lanes = 0
    if not search and not author:
        places, edges = layout([(c.hash, c.parents) for c in commits])
        commits = [c.model_copy(update={"lane": lane}) for c, lane in zip(commits, places, strict=True)]
        lanes = max([*places, *(e.lane for e in edges)], default=-1) + 1
    return History(
        commits=tuple(commits), edges=edges, lanes=lanes, more=more, branches=branches,
        uncommitted=len(_status(folder)),
    )


def layout(commits: Sequence[tuple[str, Sequence[str]]]) -> tuple[list[int], tuple[Edge, ...]]:
    """Columns for commits listed children first: each commit's lane, and the lines to their parents. A
    commit's first parent goes on in its lane down to the parent's row, so a branch reads as one straight line
    from where it forked, and a merge's other parents run in lanes of their own."""
    waiting: list[str | None] = []  # per lane, the commit its line runs down to
    places: list[int] = []
    pending: list[tuple[int, str, int]] = []  # child row, parent hash, lane of the line

    for row, (full, parents) in enumerate(commits):
        mine = [i for i, held in enumerate(waiting) if held == full]
        lane = mine[0] if mine else _free(waiting)
        for i in mine:
            waiting[i] = None
        places.append(lane)
        for n, parent in enumerate(parents):
            if n == 0:
                via = lane  # even when another line already leads there: the branch meets it at the parent
            elif parent in waiting:
                via = waiting.index(parent)  # a merge of a line that is drawn already
            else:
                via = _free(waiting, but=lane)
            waiting[via] = parent
            pending.append((row, parent, via))
        while waiting and waiting[-1] is None:
            waiting.pop()
    rows = {full: row for row, (full, _) in enumerate(commits)}
    return places, tuple(Edge(child=child, parent=rows.get(parent), lane=via) for child, parent, via in pending)


def _free(waiting: list[str | None], but: int | None = None) -> int:
    """A lane no line runs in, other than `but` (a merge's other parents leave the merge's own column)."""
    for i, held in enumerate(waiting):
        if held is None and i != but:
            return i
    waiting.append(None)
    return len(waiting) - 1


def commit(folder: Path, full: str) -> Detail:
    """What a commit is and what it changed (a merge: against its first parent, what it brought in)."""
    folder = _repository(folder)
    if not _HASH.fullmatch(full):
        raise HistoryError(f"no commit {full}", "history.no_commit", commit=full[:12])
    found = _git(
        folder, "show", "--no-patch", "--decorate=full",
        "--format=%H%x00%P%x00%an%x00%ae%x00%at%x00%cn%x00%ct%x00%D%x00%B", f"{full}^{{commit}}", "--",
        refused=("history.no_commit", {"commit": full[:12]}),
    )  # fmt: skip
    full, parents, name, email, when, committer, committed, refs, message = found.split("\0", 8)
    base = parents.split()[0] if parents else _git(folder, "hash-object", "-t", "tree", "--stdin").strip()
    text = _git(folder, "diff", "--no-color", "--no-ext-diff", "--no-textconv", "-M", "--unified=3", base, full, "--")
    other = committer != name or committed != when
    return Detail(
        hash=full, parents=tuple(parents.split()), author=name, email=email, when=int(when), refs=_refs(refs),
        committer=committer if other else "", committed=int(committed) if other else 0,
        message=message.strip("\n"), files=_files(parse_diff(text)),
    )


def working(folder: Path) -> Detail:
    """What is not committed yet: staged, unstaged and new files."""
    folder = _repository(folder)
    changed = _status(folder)
    try:
        parsed = {f.path: f for f in parse_diff(diff_text(folder, Target()))}
    except Refusal as exc:
        raise HistoryError(str(exc), "history.failed", message=str(exc)) from exc
    files = [parsed.get(path) or FileDiff(path=path, status=status) for path, status in changed]
    return Detail(hash="", files=_files(files))


def _files(diffs: Sequence[FileDiff]) -> tuple[FileChange, ...]:
    out, room = [], DIFF_LINES
    for found in diffs:
        lines = found.patch().split("\n") if found.hunks else []
        kept = lines[: max(0, min(FILE_LINES, room))]
        room -= len(kept)
        out.append(FileChange(
            path=found.path, old_path=found.old_path, status=found.status, additions=found.additions,
            deletions=found.deletions, binary=found.binary, patch="\n".join(kept), truncated=len(kept) < len(lines),
            secret=is_secret(found.path) or bool(found.old_path and is_secret(found.old_path)),
        ))  # fmt: skip
    return tuple(out)


def _status(folder: Path) -> list[tuple[str, Literal["added", "modified", "deleted", "renamed"]]]:
    """The files changed and not committed, with the paths as the repository's top folder has them."""
    fields = iter(_git(folder, "status", "--porcelain=v1", "-z", "--untracked-files=all").split("\0"))
    out: list[tuple[str, Literal["added", "modified", "deleted", "renamed"]]] = []
    for entry in fields:
        if len(entry) < 4:
            continue
        marks, path = entry[:2], entry[3:]
        if "R" in marks or "C" in marks:
            next(fields, None)  # the name it had
            out.append((path, "renamed"))
        else:
            out.append((path, "added" if "?" in marks or "A" in marks else "deleted" if "D" in marks else "modified"))
    return out


def _branches(folder: Path) -> tuple[Branch, ...]:
    listed = _git(folder, "for-each-ref", "--format=%(HEAD)%00%(refname)", "refs/heads")
    pairs = (line.split("\0", 1) for line in listed.splitlines() if "\0" in line)
    return tuple(Branch(name=ref.removeprefix("refs/heads/"), current=mark == "*") for mark, ref in pairs)


def _refs(decoration: str) -> tuple[Ref, ...]:
    """The names on a commit, from git's `%D` with full names."""
    out = []
    for name in filter(None, decoration.split(", ")):
        current = name.startswith("HEAD -> ")
        name = name.removeprefix("HEAD -> ").removeprefix("tag: ")
        if name == "HEAD":
            out.append(Ref(kind="head", name="HEAD", current=True))
        elif name.startswith("refs/heads/"):
            out.append(Ref(kind="branch", name=name.removeprefix("refs/heads/"), current=current))
        elif name.startswith("refs/remotes/"):
            if not name.endswith("/HEAD"):  # the remote's default branch, named already
                out.append(Ref(kind="remote", name=name.removeprefix("refs/remotes/")))
        elif name.startswith("refs/tags/"):
            out.append(Ref(kind="tag", name=name.removeprefix("refs/tags/")))
    return tuple(out)


def _repository(folder: Path) -> Path:
    """The top folder of the repository `folder` is in: what git names paths from, so every command runs there."""
    return Path(_git(folder, "rev-parse", "--show-toplevel", refused=("history.not_repo", {})).strip())


def _git(
    folder: Path, *args: str, ok_codes: tuple[int, ...] = (0,), refused: tuple[str, dict[str, str]] | None = None
) -> str:
    try:
        done = gitread.run(folder, args)
    except FileNotFoundError:
        raise HistoryError("git is not installed", "history.no_git") from None
    except (OSError, subprocess.SubprocessError) as exc:
        raise HistoryError(f"git did not finish: {exc}", "history.failed", message=str(exc)) from exc
    if done.returncode not in ok_codes:
        message = done.stderr.strip() or f"exit code {done.returncode}"
        code, params = refused or ("history.failed", {"message": message[:300]})
        raise HistoryError(message, code, **params)
    return done.stdout
