"""A project's git history (meitapo/history.py): read only, on the user's own repository."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter

from meitapo import history
from meitapo.app.projects import ProjectError
from meitapo.app.routes.common import AppContext, T, project_refusal, refuse

_STATUS = {"history.no_commit": 404, "history.no_branch": 404}


def router(ctx: AppContext) -> APIRouter:
    api = APIRouter()

    async def read(project_id: str, look: Callable[[Path], T]) -> T:
        try:
            folder = ctx.chats.project_folder(project_id)  # the project store is the event loop's
        except ProjectError as exc:
            raise project_refusal(exc) from exc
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

    return api
