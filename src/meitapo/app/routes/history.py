"""A project's git history (meitapo/history.py): read only, on the user's own repository. And a commit
explained by the model (app/explainer.py)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

from meitapo import history
from meitapo.app.explainer import WORKING, Explainer, ExplainError, Explanation
from meitapo.app.projects import ProjectError
from meitapo.app.routes.common import AppContext, T, project_refusal, refuse

_STATUS = {"history.no_commit": 404, "history.no_branch": 404}


class ExplainRequest(BaseModel):
    language: Literal["uk", "en"] = "en"
    again: bool = False  # write it anew, though it was written before


def router(ctx: AppContext) -> APIRouter:
    api = APIRouter()

    def folder_of(project_id: str) -> Path:
        try:
            return ctx.chats.project_folder(project_id)  # the project store is the event loop's
        except ProjectError as exc:
            raise project_refusal(exc) from exc

    async def read(project_id: str, look: Callable[[Path], T]) -> T:
        folder = folder_of(project_id)
        try:
            return await asyncio.to_thread(look, folder)  # git runs in a worker thread
        except history.HistoryError as exc:
            raise refuse(_STATUS.get(exc.code, 409), str(exc), exc.code, **exc.params) from exc

    @api.get("/api/projects/{project_id}/history")
    async def project_history(
        project_id: str, branch: str = "", search: str = "", author: str = "", path: str = "", limit: int = history.PAGE
    ) -> dict:
        found = await read(project_id, lambda folder: history.log(
            folder, branch=branch, search=search, author=author, path=path, limit=limit,
        ))  # fmt: skip
        return found.model_dump(mode="json")

    @api.get("/api/projects/{project_id}/history/working")
    async def uncommitted(project_id: str) -> dict:
        return (await read(project_id, history.working)).model_dump(mode="json")

    @api.get("/api/projects/{project_id}/commits/{full}")
    async def one_commit(project_id: str, full: str) -> dict:
        return (await read(project_id, lambda folder: history.commit(folder, full))).model_dump(mode="json")

    # -- explained by the model: `what` is a commit's hash, or "working" for the changes not committed ----

    def explainer() -> Explainer:
        if ctx.explainer is None:
            raise refuse(404, "explaining is not available", "explain.unavailable")
        return ctx.explainer

    def shown(found: Explanation | None) -> dict | None:
        return None if found is None else found.model_dump(mode="json")

    @api.get("/api/projects/{project_id}/explanations/{what}")
    async def explanation(project_id: str, what: str, language: Literal["uk", "en"] = "en") -> dict:
        now = None
        if what == WORKING:
            now = await read(project_id, history.working)  # to say when the changes moved on
        else:
            folder_of(project_id)
        return {"explanation": shown(explainer().get(project_id, what, language, now))}

    @api.post("/api/projects/{project_id}/explanations/{what}")
    async def explain(project_id: str, what: str, req: ExplainRequest) -> dict:
        look = history.working if what == WORKING else lambda folder: history.commit(folder, what)
        found = await read(project_id, look)
        folder = folder_of(project_id)
        now = (lambda: history.working(folder)) if what == WORKING else None
        try:
            made = explainer().start(project_id, what, found, req.language, req.again, now)
        except ExplainError as exc:
            raise refuse(409, str(exc), exc.code) from exc
        return made.model_dump(mode="json")

    @api.post("/api/projects/{project_id}/explanations/{what}/stop")
    async def stop_explaining(project_id: str, what: str) -> dict:
        explainer().stop(project_id, what)
        return {"ok": True}

    return api
