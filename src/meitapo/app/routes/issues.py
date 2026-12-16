"""GitHub issues and pull requests, merging, and Jira issues: a draft the user edits, created on approval."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter
from pydantic import BaseModel

from meitapo import history
from meitapo.agent import issue_draft
from meitapo.app.chat import ChatError
from meitapo.app.github import GithubService
from meitapo.app.jira import JiraService
from meitapo.app.projects import ProjectError
from meitapo.app.pulls import PullWatcher
from meitapo.app.routes.common import AppContext, T, project_refusal, refuse, review_service
from meitapo.errors import Refusal
from meitapo.github.merge import Method
from meitapo.review.service import ReviewService
from meitapo.review.source import SourceError

log = logging.getLogger(__name__)


class IssueRequest(BaseModel):
    title: str
    body: str


class PullRequestBody(BaseModel):
    """What the pull request sheet sends when the user approves it."""

    title: str
    body: str
    branch: str
    base: str
    files: list[str] = []  # none, with the branch already checked out: push it and open the pull request
    auto_merge: bool = False  # Meitapo merges it once the checks pass (decision 99): the user's tick in the sheet
    merge_method: Method = "squash"


class JiraIssueRequest(BaseModel):
    title: str
    body: str
    project: str = ""  # the project key the sheet names; "" keeps the one in the settings


# The GitHub service's refusals that are not the user's input: a download or a gh failure is 502.
# What the user chose that cannot work (a branch name, a file) is 422; a state of the repository is 409.
_GITHUB_STATUS = {
    "github.download_failed": 502, "github.failed": 502, "github.push_failed": 502,
    "github.bad_branch": 422, "github.bad_file": 422, "github.secret_file": 422, "github.no_changes": 422,
    "github.title_empty": 422, "github.title_long": 422, "github.body_long": 422,
    "github.pull_unknown": 404, "github.pull_not_ready": 409, "github.pull_watching": 409,
}  # fmt: skip


# Jira's refusals: what Jira or its network did is 502 (a rejection too); what the user typed is 422.
_JIRA_STATUS = {
    "jira.unreachable": 502, "jira.failed": 502, "jira.rejected": 502, "jira.unauthorized": 502,
    "jira.no_project": 404, "jira.not_configured": 409, "jira.no_issue_type": 409,
    "jira.bad_site": 422, "jira.bad_project": 422, "jira.title_empty": 422, "jira.title_long": 422,
    "jira.body_long": 422,
}  # fmt: skip


def router(ctx: AppContext) -> APIRouter:
    api = APIRouter()

    def reviews() -> ReviewService:
        return review_service(ctx)

    # -- GitHub issues (app/github.py): a draft the user edits, then created on approval --

    def _github() -> GithubService:
        if ctx.github is None:
            raise refuse(404, "no GitHub service", "github.not_ready")
        return ctx.github

    def _github_call(action: Callable[[], T]) -> T:
        try:
            return action()
        except Refusal as exc:
            raise refuse(_GITHUB_STATUS.get(exc.code, 409), str(exc), exc.code, **exc.params) from exc

    @api.get("/api/github/status")
    async def github_status() -> dict:
        return (await asyncio.to_thread(_github().status)).model_dump(mode="json")

    @api.get("/api/projects/{project_id}/pulls")
    async def project_pulls(project_id: str) -> dict:
        """The repository's pull requests, for the git history."""
        try:
            folder = ctx.chats.project_folder(project_id)
        except ProjectError as exc:
            raise project_refusal(exc) from exc
        gh = _github()
        repo, listed = await asyncio.to_thread(_github_call, lambda: gh.pulls(folder))
        try:
            here = await asyncio.to_thread(history.present, folder, [h for p in listed for h in (p.head, p.merge)])
        except history.HistoryError:
            here = ()  # the history says why where it reads it
        return {"repo": repo, "pulls": [p.model_dump(mode="json") for p in listed], "here": here}

    # -- GitHub pull requests (decision 98): a draft the user edits, then a branch, a commit, a push --

    async def _pull_draft(project_id: str, request: str, changed: list[Path]) -> dict:
        try:
            folder = ctx.chats.project_folder(project_id)
        except ProjectError as exc:
            raise project_refusal(exc) from exc
        gh = _github()
        try:
            repo, code = await asyncio.to_thread(gh.repo_of, folder), ""
        except Refusal as exc:
            repo, code = "", exc.code
        state = await asyncio.to_thread(_github_call, lambda: gh.pull_state(folder, changed))
        chosen = [f.path for f in state.files if f.selected]
        diff = await asyncio.to_thread(gh.pull_diff, folder, chosen, state.base, state.resume, ctx.chats.pull_diff_limit())
        try:
            draft = await ctx.chats.draft_pull(request, chosen, diff)
        except ChatError as exc:
            raise refuse(409, str(exc), exc.code, **exc.params) from exc
        branch = state.branch if state.resume else await asyncio.to_thread(gh.suggest_branch, folder, draft.title)
        return {
            "title": draft.title, "body": draft.body, "repo": repo, "repo_code": code,
            "scope": f"/projects/{project_id}", **state.model_dump(mode="json") | {"branch": branch},
        }  # fmt: skip

    @api.post("/api/tasks/{task_id}/pull/draft")
    async def draft_task_pull(task_id: str) -> dict:
        try:
            project_id, request, changed = ctx.chats.pull_source_task(task_id)
        except ChatError as exc:
            raise refuse(404 if exc.code == "task.missing" else 409, str(exc), exc.code, **exc.params) from exc
        return await _pull_draft(project_id, request, changed)

    @api.post("/api/features/{feature_id}/pull/draft")
    async def draft_feature_pull(feature_id: str) -> dict:
        try:
            project_id, request, changed = ctx.chats.pull_source_feature(feature_id)
        except ProjectError as exc:
            raise refuse(404 if exc.code in ("feature.missing", "project.missing") else 409, str(exc), exc.code, **exc.params) from exc
        return await _pull_draft(project_id, request, changed)

    @api.post("/api/projects/{project_id}/pulls")
    async def create_pull(project_id: str, req: PullRequestBody) -> dict:
        try:
            folder = ctx.chats.project_folder(project_id)
        except ProjectError as exc:
            raise project_refusal(exc) from exc
        if req.auto_merge and ctx.pulls is None:
            raise refuse(404, "no pull request watcher", "github.not_ready")  # refused before anything is made
        made = await asyncio.to_thread(
            _github_call, lambda: _github().create_pull(folder, req.branch, req.base, req.files, req.title, req.body)
        )
        watch = None
        if req.auto_merge and ctx.pulls is not None:
            try:
                watch = ctx.pulls.watch(
                    repo=made.repo, number=made.number, url=made.url, title=req.title, branch=made.branch,
                    base=req.base.strip(), head=made.head, method=req.merge_method,
                )  # fmt: skip
            except (Refusal, ValueError):
                log.exception("the pull request was made but could not be watched")  # the answer still carries its address
        return made.model_dump(mode="json") | {"watch": watch.model_dump(mode="json", exclude={"failures"}) if watch else None}

    # -- Pull requests Meitapo merges when they are ready (decision 99) ---------------------------

    def _pulls() -> PullWatcher:
        if ctx.pulls is None:
            raise refuse(404, "no pull request watcher", "github.not_ready")
        return ctx.pulls

    @api.get("/api/pulls")
    def list_pulls() -> dict:
        return {"pulls": _pulls().views()}

    @api.post("/api/pulls/{watch_id}/merge")
    async def merge_pull(watch_id: str) -> dict:
        watch = await asyncio.to_thread(_github_call, lambda: _pulls().merge_now(watch_id))
        return watch.model_dump(mode="json", exclude={"failures"})

    @api.post("/api/pulls/{watch_id}/stop")
    def stop_pull(watch_id: str) -> dict:
        return _github_call(lambda: _pulls().stop(watch_id)).model_dump(mode="json", exclude={"failures"})

    @api.delete("/api/pulls/{watch_id}")
    def forget_pull(watch_id: str) -> dict:
        _github_call(lambda: _pulls().forget(watch_id))
        return {"ok": True}

    # -- Jira issues (app/jira.py, decision 95): the same sheet, created on approval -----------

    def _jira() -> JiraService:
        if ctx.jira is None:
            raise refuse(404, "no Jira service", "jira.not_ready")
        return ctx.jira

    @api.get("/api/jira/status")
    def jira_status() -> dict:
        return _jira().status().model_dump(mode="json")

    @api.post("/api/jira/issues")
    async def create_jira_issue(req: JiraIssueRequest) -> dict:
        try:
            made = await asyncio.to_thread(_jira().create_issue, req.title, req.body, req.project)
        except Refusal as exc:
            raise refuse(_JIRA_STATUS.get(exc.code, 409), str(exc), exc.code, **exc.params) from exc
        return made.model_dump(mode="json")

    async def _draft_answer(folder: Path, draft: issue_draft.Draft, scope: str) -> dict:
        """The draft as the sheet shows it. `scope` is where the approved issue is created (its routes).
        A folder with no GitHub remote still gets its draft (a Jira issue needs no repository): the code
        says why there is no repository, and the GitHub sheet refuses with it."""
        try:
            repo, code = await asyncio.to_thread(_github().repo_of, folder), ""
        except Refusal as exc:
            repo, code = "", exc.code
        return {"title": draft.title, "body": draft.body, "repo": repo, "repo_code": code, "scope": scope}

    async def _project_draft_answer(project_id: str, draft: issue_draft.Draft) -> dict:
        try:
            folder = ctx.chats.project_folder(project_id)
        except ProjectError as exc:
            raise project_refusal(exc) from exc
        return await _draft_answer(folder, draft, f"/projects/{project_id}")

    @api.post("/api/tasks/{task_id}/issue/draft")
    async def draft_task_issue(task_id: str) -> dict:
        try:
            project_id, draft = await ctx.chats.draft_issue(task_id)
        except ChatError as exc:
            raise refuse(404 if exc.code == "task.missing" else 409, str(exc), exc.code, **exc.params) from exc
        return await _project_draft_answer(project_id, draft)

    @api.post("/api/features/{feature_id}/issue/draft")
    async def draft_feature_issue(feature_id: str) -> dict:
        try:
            project_id, draft = await ctx.chats.draft_feature_issue(feature_id)
        except ProjectError as exc:
            raise refuse(404 if exc.code in ("feature.missing", "project.missing") else 409, str(exc), exc.code, **exc.params) from exc
        except ChatError as exc:
            raise refuse(409, str(exc), exc.code, **exc.params) from exc
        return await _project_draft_answer(project_id, draft)

    @api.post("/api/reviews/{review_id}/findings/{finding_id}/issue/draft")
    async def draft_finding_issue(review_id: str, finding_id: str) -> dict:
        try:
            draft = await reviews().draft_issue(review_id, finding_id, home=str(Path.home()))
            review = reviews().get(review_id)
        except SourceError as exc:
            missing = exc.code in ("review.missing", "review.finding_missing")
            raise refuse(404 if missing else 409, str(exc), exc.code, **exc.params) from exc
        return await _draft_answer(Path(review.repo_path), draft, f"/reviews/{review_id}")

    @api.post("/api/projects/{project_id}/issues")
    async def create_issue(project_id: str, req: IssueRequest) -> dict:
        try:
            folder = ctx.chats.project_folder(project_id)
        except ProjectError as exc:
            raise project_refusal(exc) from exc
        made = await asyncio.to_thread(_github_call, lambda: _github().create_issue(folder, req.title, req.body))
        return made.model_dump(mode="json")

    @api.post("/api/reviews/{review_id}/issues")
    async def create_review_issue(review_id: str, req: IssueRequest) -> dict:
        try:
            review = reviews().get(review_id)
        except SourceError as exc:
            raise refuse(404, str(exc), exc.code, **exc.params) from exc
        made = await asyncio.to_thread(_github_call, lambda: _github().create_issue(Path(review.repo_path), req.title, req.body))
        return made.model_dump(mode="json")

    return api
