"""Code reviews: run, keep, show progress, and apply suggested fixes.

    git diff ──► files ──► checks (syntax, ruff) ──► model, one file at a time
                                                        │
                       overview of the whole change ◄───┘

A suggested fix is never written directly: it becomes a proposed change
(a diff) the user approves, exactly like the agent's own edits, and it can
be undone.
"""

from __future__ import annotations

import asyncio
import builtins
import logging
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, Field

from meitapo.agent import issue_draft, structured
from meitapo.agent.changes import ChangeError, ChangeLog, ChangeView, view
from meitapo.agent.workspace import PathError, Policy
from meitapo.app.events import EventBus
from meitapo.paths import data_dir
from meitapo.review import reviewer
from meitapo.review.checks import run_checks
from meitapo.review.diff import parse_diff
from meitapo.review.source import SourceError, Target, diff_text, repo_root

log = logging.getLogger(__name__)


def _failure(exc: Exception) -> tuple[str, str]:
    """Why a review stopped: the English detail, and the code the interface says."""
    if isinstance(exc, reviewer.ReviewError) and exc.code:
        return str(exc), exc.code
    if isinstance(exc, httpx.HTTPError):
        return f"{type(exc).__name__}: {exc}", "review.model_unreachable"
    return f"{type(exc).__name__}: {exc}", "review.failed"

Severity = Literal["bug", "security", "performance", "style", "suggestion"]


def _id() -> str:
    return uuid.uuid4().hex[:12]


class Finding(BaseModel):
    id: str = Field(default_factory=_id)
    severity: Severity
    line: int | None = None
    title: str
    explanation: str = ""
    old_code: str = ""
    new_code: str = ""
    source: Literal["model", "python", "ruff"] = "model"
    code: str = ""  # set for tool findings the UI words itself
    change: ChangeView | None = None  # the fix, once the user asked to apply it


class FileReview(BaseModel):
    path: str
    status: str
    additions: int
    deletions: int
    patch: str
    state: Literal["waiting", "reviewing", "done", "skipped", "error"] = "waiting"
    skipped: str | None = None  # why it was not reviewed
    summary: str = ""
    findings: list[Finding] = []
    error: str | None = None  # in English: the detail, and the fallback
    error_code: str | None = None  # what the interface says (refusal.<code>)


class Review(BaseModel):
    id: str = Field(default_factory=_id)
    repo: str  # as shown: ~/...
    repo_path: str
    target: Target
    status: Literal["running", "done", "stopped", "error"] = "running"
    created: float = Field(default_factory=time.time)
    overview: str = ""
    files: list[FileReview] = []
    error: str | None = None  # in English: the detail, and the fallback
    error_code: str | None = None  # what the interface says (refusal.<code>)

    def summary(self) -> dict:
        return {
            "id": self.id,
            "repo": self.repo,
            "target": self.target.model_dump(),
            "status": self.status,
            "created": self.created,
            "files": len(self.files),
            "findings": sum(len(f.findings) for f in self.files),
        }


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _fix_is_sound(path: str, current: str | None, old: str, new: str) -> bool:
    """Keep a model's fix only if it can be applied and, for Python, still compiles.
    (It may still be wrong: the user sees the diff and decides.)"""
    if current is None or not old.strip() or old == new or current.count(old) != 1:
        return False
    if path.endswith(".py"):
        try:
            compile(current.replace(old, new, 1), path, "exec")
        except SyntaxError:
            return False
        if _same_code(old, new):
            return False  # e.g. only a comment was added: not a fix
    return True


def _same_code(old: str, new: str) -> bool:
    """Whether two Python snippets mean the same code (comments and spacing aside)."""
    import ast
    import textwrap

    try:
        return ast.dump(ast.parse(textwrap.dedent(old))) == ast.dump(ast.parse(textwrap.dedent(new)))
    except SyntaxError:
        return False


class ReviewService:
    def __init__(
        self,
        bus: EventBus,
        base_url: Callable[[], str | None],
        policy: Callable[[], Policy],
        changes: ChangeLog,
        root: Path | None = None,
        language: str | None = None,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self.bus = bus
        self._base_url = base_url
        self._policy = policy
        self.changes = changes
        self.root = root or data_dir() / "reviews"
        self._language = language
        self._client_factory = client_factory or (lambda: httpx.AsyncClient(timeout=httpx.Timeout(10.0, read=600.0)))
        self._reviews: dict[str, Review] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        # Deleted while running: the cancelled review's cleanup must not write it back.
        self._deleted: set[str] = set()
        self._load()

    # -- storage and queries --------------------------------------------------------

    def _load(self) -> None:
        if not self.root.is_dir():
            return
        for path in self.root.glob("*.json"):
            try:
                review = Review.model_validate_json(path.read_text())
            except (OSError, ValueError):
                continue
            if review.status == "running":
                review.status = "stopped"
            self._reviews[review.id] = review

    def _save(self, review: Review) -> None:
        if review.id in self._deleted:
            return
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.root / f"{review.id}.tmp"
        tmp.write_text(review.model_dump_json())
        tmp.replace(self.root / f"{review.id}.json")
        self.bus.publish("review", review=review.model_dump(mode="json"))

    def list(self) -> list[dict]:
        return [r.summary() for r in sorted(self._reviews.values(), key=lambda r: r.created, reverse=True)]

    def get(self, review_id: str) -> Review:
        try:
            return self._reviews[review_id]
        except KeyError:
            raise SourceError(f"no review {review_id}", "review.missing") from None

    def finding_of(self, review_id: str, finding_id: str) -> tuple[FileReview, Finding]:
        for file in self.get(review_id).files:
            for finding in file.findings:
                if finding.id == finding_id:
                    return file, finding
        raise SourceError(f"no finding {finding_id}", "review.finding_missing")

    async def draft_issue(self, review_id: str, finding_id: str, home: str = "") -> issue_draft.Draft:
        """A GitHub issue drafted from one finding (agent/issue_draft.py). Nothing is created here."""
        file, finding = self.finding_of(review_id, finding_id)
        base_url = self._base_url()
        if base_url is None:
            raise SourceError("the model is not ready yet", "model.not_ready")
        request = issue_draft.finding_request(
            file.path, finding.severity, finding.line, finding.title, finding.explanation, finding.old_code, finding.new_code
        )  # fmt: skip
        async with self._client_factory() as client:
            try:
                return await issue_draft.derive(client, base_url, request, home=home)
            except (structured.StructuredError, httpx.HTTPError) as exc:
                raise SourceError(f"the issue could not be drafted: {exc}", "github.draft_failed", detail=exc) from exc

    def delete(self, review_id: str) -> None:
        self._deleted.add(review_id)
        self.stop(review_id)
        self._reviews.pop(review_id, None)
        (self.root / f"{review_id}.json").unlink(missing_ok=True)
        self.bus.publish("reviews", reviews=self.list())

    # -- running ----------------------------------------------------------------------

    def start(self, folder: str, target: Target) -> Review:
        """Read the diff now (so errors show at once), then review in the background. On
        the event loop; `start_async` reads the diff in a thread instead."""
        repo, files = self.read(folder, target)
        return self.begin(repo, target, files)

    async def start_async(self, folder: str, target: Target) -> Review:
        """As `start`, with git run in a worker thread: one `git diff` per untracked file
        can take seconds, and the loop serves every chat's stream meanwhile."""
        repo, files = await asyncio.to_thread(self.read, folder, target)
        return self.begin(repo, target, files)

    def read(self, folder: str, target: Target) -> tuple[Path, builtins.list]:
        """The repository and its changed files; no state is touched (safe in a thread)."""
        if self._base_url() is None:
            raise SourceError("the model is not ready yet", "model.not_ready")
        policy = self._policy()
        try:
            repo = repo_root(policy.locate(folder))
        except PathError as exc:
            raise SourceError(str(exc), "review.unreachable", folder=folder) from exc
        files = parse_diff(diff_text(repo, target))
        if not files:
            raise SourceError("there are no changes to review", "review.no_changes")
        return repo, files

    def begin(self, repo: Path, target: Target, files: builtins.list) -> Review:
        """Record the review and start reviewing it (on the event loop)."""
        policy = self._policy()
        review = Review(
            repo=policy.show(repo),
            repo_path=str(repo),
            target=target,
            files=[
                FileReview(
                    path=f.path, status=f.status, additions=f.additions, deletions=f.deletions, patch=f.patch(),
                    state="skipped" if f.skip_reason() else "waiting", skipped=f.skip_reason(),
                )  # fmt: skip
                for f in files
            ],
        )
        self._reviews[review.id] = review
        self._save(review)
        self.bus.publish("reviews", reviews=self.list())
        diffs = {f.path: f for f in files}
        self._tasks[review.id] = asyncio.get_running_loop().create_task(self._run(review, diffs))
        return review

    def stop(self, review_id: str) -> None:
        task = self._tasks.get(review_id)
        if task and not task.done():
            task.cancel()

    async def _run(self, review: Review, diffs: dict) -> None:
        repo = Path(review.repo_path)
        try:
            todo = [f for f in review.files if f.state == "waiting"]
            checks = await asyncio.to_thread(run_checks, repo, [f.path for f in todo])
            async with self._client_factory() as client:
                for file in todo:
                    base_url = self._base_url()
                    if base_url is None:
                        raise reviewer.ReviewError("the model stopped", "review.model_stopped")
                    file.state = "reviewing"
                    self._save(review)
                    mine = [c for c in checks if c.path == file.path]
                    file.findings = [
                        Finding(severity=c.severity, line=c.line, title=c.title, explanation=c.explanation, source=c.source, code=c.code)  # type: ignore[arg-type]
                        for c in mine
                    ]
                    try:
                        verdict = await reviewer.review_file(client, base_url, diffs[file.path], mine, self._language)
                        file.summary = verdict.summary
                        current = _read(repo / file.path)
                        tool_lines = {c.line for c in mine}
                        for f in verdict.findings:
                            if f.line in tool_lines:
                                continue  # a tool already found this, exactly and better explained
                            keep = _fix_is_sound(file.path, current, f.old_code, f.new_code)
                            file.findings.append(
                                Finding(
                                    severity=f.severity, line=f.line, title=f.title, explanation=f.explanation,  # type: ignore[arg-type]
                                    old_code=f.old_code if keep else "", new_code=f.new_code if keep else "",
                                )  # fmt: skip
                            )
                        file.state = "done"
                    except Exception as exc:  # one file's failure ends that file, not the review
                        if not isinstance(exc, (httpx.HTTPError, reviewer.ReviewError)):
                            log.exception("reviewing %s failed", file.path)
                        file.state = "error"
                        file.error, file.error_code = _failure(exc)
                    self._save(review)
                summaries = [(f.path, f.summary) for f in review.files if f.summary]
                if len(summaries) > 1 and (base_url := self._base_url()):  # one file: its summary says it all
                    review.overview = await reviewer.overview(client, base_url, summaries, self._language)
            review.status = "done"
        except asyncio.CancelledError:
            review.status = "stopped"
        except Exception as exc:  # a review never stays "running" with nothing running
            if not isinstance(exc, (httpx.HTTPError, reviewer.ReviewError)):
                log.exception("review %s failed", review.id)
            review.status = "error"
            review.error, review.error_code = _failure(exc)
        finally:
            for file in review.files:
                if file.state in ("waiting", "reviewing"):
                    file.state = "skipped"  # nothing reviews it any more
            self._save(review)
            self.bus.publish("reviews", reviews=self.list())

    # -- fixes --------------------------------------------------------------------------

    def _finding(self, review: Review, finding_id: str) -> tuple[FileReview, Finding]:
        for file in review.files:
            for finding in file.findings:
                if finding.id == finding_id:
                    return file, finding
        raise SourceError("no such finding", "finding.missing")

    def propose_fix(self, review_id: str, finding_id: str) -> ChangeView:
        """Turn a suggested fix into a proposed change the user can approve."""
        review = self.get(review_id)
        file, finding = self._finding(review, finding_id)
        if not finding.old_code.strip():
            raise SourceError("this finding has no fix to apply", "finding.no_fix")
        policy = self._policy()
        try:
            # Through the policy, as every write: a symlink is what it points to, and
            # secrets and Meitapo's own data are never written.
            target = policy.locate(str(Path(review.repo_path) / file.path))
            policy.check_write(target)
            current = target.read_text(encoding="utf-8")
        except (PathError, OSError, ValueError) as exc:  # ValueError: not UTF-8 text
            raise SourceError(str(exc), "finding.unwritable", path=file.path) from exc
        count = current.count(finding.old_code)
        if count != 1:
            if count == 0:
                raise SourceError("the fix no longer matches the file", "finding.stale")
            raise SourceError("the fix matches several places; edit by hand", "finding.ambiguous")
        change = self.changes.propose(review.id, target, policy.show(target), current.replace(finding.old_code, finding.new_code, 1))
        finding.change = view(change)
        self._save(review)
        return finding.change

    def decide_fix(self, review_id: str, finding_id: str, approve: bool) -> ChangeView:
        review = self.get(review_id)
        _, finding = self._finding(review, finding_id)
        if finding.change is None:
            raise SourceError("no fix was proposed for this finding", "finding.not_proposed")
        try:
            change = self.changes.apply(finding.change.id) if approve else self.changes.reject(finding.change.id)
        except ChangeError as exc:
            try:
                finding.change = view(self.changes.get(finding.change.id))
                self._save(review)
            except ChangeError:
                pass  # the record is gone: the finding keeps the change as it was shown
            raise SourceError(str(exc)) from exc
        finding.change = view(change)
        self._save(review)
        return finding.change

    def undo_fix(self, review_id: str, finding_id: str) -> ChangeView:
        review = self.get(review_id)
        _, finding = self._finding(review, finding_id)
        if finding.change is None:
            raise SourceError("no fix was applied for this finding", "finding.not_applied")
        try:
            finding.change = view(self.changes.undo(finding.change.id))
        except ChangeError as exc:
            raise SourceError(str(exc)) from exc
        self._save(review)
        return finding.change
