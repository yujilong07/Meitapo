"""What runs for a project: its programs and containers (meitapo/running.py, decision 118). Read only."""

from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter

from meitapo import running
from meitapo.app.projects import ProjectError
from meitapo.app.routes.common import AppContext, project_refusal, refuse
from meitapo.errors import Refusal

_STATUS = {"running.not_here": 404, "running.unavailable": 404, "running.log_failed": 409}
_LIVE = ("starting", "running")


def router(ctx: AppContext) -> APIRouter:
    api = APIRouter()

    def watcher() -> running.Watcher:
        if ctx.running is None:
            raise refuse(404, "looking at what runs is not available", "running.unavailable")
        return ctx.running

    def folder_of(project_id: str):
        try:
            return ctx.chats.project_folder(project_id)  # the project store is the event loop's
        except ProjectError as exc:
            raise project_refusal(exc) from exc

    @api.get("/api/projects/{project_id}/running")
    async def what_runs(project_id: str) -> dict:
        """The programs that listen in the project's folder, its containers and the engines that were asked,
        and the previews Meitapo itself runs for it."""
        looking = watcher()
        folder = folder_of(project_id)
        seen = await asyncio.to_thread(looking.look, folder)  # reads the system's tables and asks the engines
        previews = [] if ctx.previews is None else [v for v in ctx.previews.views() if v["project_id"] == project_id and v["state"] in _LIVE]
        return {**seen.model_dump(mode="json"), "previews": previews}

    @api.get("/api/projects/{project_id}/running/containers/{engine}/{container_id}/log")
    async def container_log(project_id: str, engine: Literal["docker", "podman"], container_id: str) -> dict:
        looking = watcher()
        folder = folder_of(project_id)
        try:
            return {"log": await asyncio.to_thread(looking.log, folder, engine, container_id)}
        except Refusal as exc:
            raise refuse(_STATUS.get(exc.code, 409), str(exc), exc.code, **exc.params) from exc

    return api
