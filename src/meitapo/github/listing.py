"""A repository's pull requests as gh lists them, for the git history: where each one is, and the commits
that mark it on the graph. The parsing is pure; the gh call goes through a runner as in cli.py."""

from __future__ import annotations

import json
import subprocess
from typing import Literal

from pydantic import BaseModel, ConfigDict

from meitapo.errors import Refusal
from meitapo.github.cli import ISSUE_TIMEOUT, Runner, last_line, run
from meitapo.github.merge import NOT_LOGGED_IN, read_checks

LIMIT = 50  # open ones read, and as many of the newest
BODY_LENGTH = 4000  # characters of a description kept
_FIELDS = (
    "number,title,state,isDraft,author,baseRefName,headRefName,headRefOid,mergeCommit,url,"
    "reviewDecision,statusCheckRollup,body,isCrossRepository"
)
_REVIEWS = {"APPROVED": "approved", "CHANGES_REQUESTED": "changes_requested", "REVIEW_REQUIRED": "required"}


class Listed(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    number: int
    title: str
    state: Literal["open", "draft", "merged", "closed"]
    author: str
    base: str
    branch: str  # the one it brings
    fork: bool  # that branch is in another repository: a plain fetch does not bring it
    head: str  # that branch's last commit
    merge: str  # the commit that brought it into the base, once merged
    url: str  # its page; "" when gh gave no github.com address
    review: Literal["", "approved", "changes_requested", "required"]
    ok: int  # checks that passed
    pending: int
    failed: tuple[str, ...]  # names of those that did not pass
    body: str


def parse_list(text: str) -> tuple[Listed, ...]:
    """gh's `pr list --json` answer. A refusal when it is not one; an entry that cannot be read is left out."""
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if not isinstance(data, list):
        raise Refusal("gh answered no list of pull requests", "github.failed", detail="no list of pull requests")
    return tuple(found for item in data if (found := _parse(item)) is not None)


def _parse(item: object) -> Listed | None:
    if not isinstance(item, dict) or not isinstance(item.get("number"), int) or not isinstance(item.get("title"), str):
        return None
    state = str(item.get("state") or "").lower()
    if state == "open" and item.get("isDraft") is True:
        state = "draft"
    if state not in ("open", "draft", "merged", "closed"):
        return None
    author, merged, rollup = item.get("author"), item.get("mergeCommit"), item.get("statusCheckRollup")
    url = str(item.get("url") or "")
    checks = read_checks(rollup if isinstance(rollup, list) else [])
    return Listed(
        number=item["number"],
        title=item["title"],
        state=state,  # type: ignore[arg-type]
        author=str(author.get("login") or "") if isinstance(author, dict) else "",
        base=str(item.get("baseRefName") or ""),
        branch=str(item.get("headRefName") or ""),
        fork=item.get("isCrossRepository") is True,
        head=str(item.get("headRefOid") or ""),
        merge=str(merged.get("oid") or "") if isinstance(merged, dict) else "",
        url=url if url.startswith("https://github.com/") else "",
        review=_REVIEWS.get(str(item.get("reviewDecision") or "").upper(), ""),  # type: ignore[arg-type]
        ok=checks.ok,
        pending=checks.pending,
        failed=checks.failed,
        body=str(item.get("body") or "")[:BODY_LENGTH],
    )


def list_pulls(binary: str, repo: str, runner: Runner = run) -> tuple[Listed, ...]:
    """The pull requests of `repo` (owner/name), the newest number first: those still open, however old, and
    the newest of all."""
    found = {p.number: p for state in ("open", "all") for p in _list(binary, repo, state, runner)}
    return tuple(found[number] for number in sorted(found, reverse=True))


def _list(binary: str, repo: str, state: str, runner: Runner) -> tuple[Listed, ...]:
    argv = [binary, "pr", "list", f"--repo={repo}", f"--state={state}", f"--limit={LIMIT}", f"--json={_FIELDS}"]
    try:
        done = runner(argv, "", ISSUE_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refusal(f"gh could not run: {exc}", "github.failed", detail=exc) from exc
    if done.returncode != 0:
        if NOT_LOGGED_IN.search(done.stderr):
            raise Refusal("gh is not logged in to GitHub", "github.not_logged_in")
        said = last_line(done.stderr) or f"exit code {done.returncode}"
        raise Refusal(f"gh failed: {said}", "github.failed", detail=said)
    return parse_list(done.stdout)
