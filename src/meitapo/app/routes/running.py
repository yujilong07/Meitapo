"""What runs for a project: its programs and containers (meitapo/running.py, decision 118). Looking is read only;
starting and stopping is the user's press (decision 124): this API is the one the window calls, and the model has no
tool that reaches it."""

from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from meitapo import explain, redact, running, tomodel
from meitapo.app.explainer import ExplainError
from meitapo.app.projects import ProjectError
from meitapo.app.routes.common import AppContext, project_refusal, refuse
from meitapo.errors import Refusal

_STATUS = {
    "running.not_here": 404, "running.unavailable": 404, "running.log_failed": 409, "running.action_failed": 409,
    "running.would_not_stop": 409, "running.not_allowed": 403,
}  # fmt: skip
_LIVE = ("starting", "running")


MOST_LOG = 200_000  # characters of an output the window may hand over to be shown or explained


class LogText(BaseModel):
    model_config = ConfigDict(extra="forbid")

    log: str = Field(max_length=MOST_LOG)  # what the window shows now


class ExplainLog(BaseModel):
    """What the user saw, and agreed to send: `text` is what `prepare` gave back."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["container", "preview"]
    id: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,80}$")
    name: str = Field(max_length=200)  # the container's, or the preview's title
    text: str = Field(max_length=MOST_LOG)
    language: Literal["uk", "en"] = "en"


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

    # -- the output explained by the model: on the user's press, after they have seen what goes (decision 125) --

    @api.post("/api/projects/{project_id}/running/log/prepare")
    async def prepare_log(project_id: str, body: LogText) -> dict:
        """What would go to the model of this output: the end that fits its room, with the obvious secrets hidden
        and counted. Nothing is sent."""
        folder_of(project_id)
        room = ctx.explainer.log_room() if ctx.explainer is not None else explain.LOG_ROOM
        hidden = tomodel.current().shown(body.log)[0]  # hidden before it is cut: a key's first line may be cut off
        text, cut = explain.tail(hidden, room)
        return {"text": text, "hidden": redact.count_hidden(text), "chars": len(text), "cut": cut}

    @api.post("/api/projects/{project_id}/running/log/explain")
    async def explain_log(project_id: str, body: ExplainLog) -> dict:
        folder_of(project_id)
        if ctx.explainer is None:
            raise refuse(404, "explaining is not available", "explain.unavailable")
        try:
            made = ctx.explainer.start_log(project_id, f"log-{body.kind}-{body.id}", body.kind, body.name, body.text, body.language)
        except ExplainError as exc:
            raise refuse(409, str(exc), exc.code) from exc
        return made.model_dump(mode="json")

    return api
