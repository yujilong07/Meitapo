"""What runs for a project: its programs and containers (meitapo/running.py, decision 118). Looking is read only;
starting and stopping is the user's press (decision 124): this API is the one the window calls, and the model has no
tool that reaches it."""

from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict

from meitapo import running
from meitapo.app.projects import ProjectError
from meitapo.app.routes.common import AppContext, project_refusal, refuse
from meitapo.errors import Refusal

_STATUS = {
    "running.not_here": 404, "running.unavailable": 404, "running.log_failed": 409, "running.action_failed": 409,
    "running.would_not_stop": 409, "running.not_allowed": 403,
}  # fmt: skip
_LIVE = ("starting", "running")


class StopProgram(BaseModel):
    model_config = ConfigDict(extra="forbid")

    started: float  # when the program the user saw began: a pid alone could be another process by now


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

    @api.post("/api/projects/{project_id}/running/containers/{engine}/{container_id}/{action}")
    async def container_action(project_id: str, engine: Literal["docker", "podman"], container_id: str, action: str) -> dict:
        looking = watcher()
        folder = folder_of(project_id)
        try:
            await asyncio.to_thread(looking.container_action, folder, engine, container_id, action)
        except Refusal as exc:
            raise refuse(_STATUS.get(exc.code, 409), str(exc), exc.code, **exc.params) from exc
        return {"ok": True}

    @api.post("/api/projects/{project_id}/running/programs/{pid}/stop")
    async def stop_program(project_id: str, pid: int, body: StopProgram) -> dict:
        looking = watcher()
        folder = folder_of(project_id)
        try:
            await asyncio.to_thread(looking.stop_program, folder, pid, body.started)
        except Refusal as exc:
            raise refuse(_STATUS.get(exc.code, 409), str(exc), exc.code, **exc.params) from exc
        return {"ok": True}

    return api
