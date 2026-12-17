"""Projects, their memory, skills and features."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from meitapo.app import project_files
from meitapo.app.chat import ChatError
from meitapo.app.projects import ProjectError
from meitapo.app.routes.common import AppContext, project_refusal, refuse
from meitapo.errors import Refusal
from meitapo.settings import load_settings


class ProjectRequest(BaseModel):
    folder: str
    name: str = ""


class ProjectPatch(BaseModel):
    name: str


class MemoryRequest(BaseModel):
    text: str  # the whole project memory, as the user saved it


class FeatureRequest(BaseModel):
    title: str
    details: str = ""


class SplitRequest(BaseModel):
    request: str


class FeaturePatch(BaseModel):
    title: str | None = None
    details: str | None = None
    done: bool | None = None


class StartRequest(BaseModel):
    thinking: bool | None = None  # None: use the saved setting


def _memory_view(memory: project_files.Memory) -> dict:
    return {"path": memory.shown, "text": memory.text, "exists": memory.exists}


def router(ctx: AppContext) -> APIRouter:
    api = APIRouter()

    # -- projects -------------------------------------------------------------------

    @api.post("/api/projects")
    async def create_project(req: ProjectRequest) -> dict:
        try:
            return ctx.chats.new_project(req.folder, req.name).model_dump(mode="json")
        except ProjectError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.patch("/api/projects/{project_id}")
    async def rename_project(project_id: str, req: ProjectPatch) -> dict:
        try:
            ctx.chats.rename_project(project_id, req.name)
        except ProjectError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"ok": True}

    @api.delete("/api/projects/{project_id}")
    async def delete_project(project_id: str) -> dict:
        try:
            ctx.chats.delete_project(project_id)
        except ProjectError as exc:
            raise HTTPException(404, str(exc)) from exc
        if ctx.previews is not None:  # a removed project's preview does not run on without it
            await asyncio.to_thread(ctx.previews.stop_project, project_id)
        return {"ok": True}

    @api.get("/api/projects/{project_id}/memory")
    async def get_project_memory(project_id: str) -> dict:
        try:
            return _memory_view(ctx.chats.project_memory(project_id))
        except ProjectError as exc:
            raise project_refusal(exc) from exc

    @api.put("/api/projects/{project_id}/memory")
    async def save_project_memory(project_id: str, req: MemoryRequest) -> dict:
        try:
            return _memory_view(ctx.chats.save_project_memory(project_id, req.text))
        except ProjectError as exc:
            raise project_refusal(exc) from exc

    @api.get("/api/projects/{project_id}/skills")
    async def get_project_skills(project_id: str) -> dict:
        try:
            found = ctx.chats.project_skills(project_id)
        except ProjectError as exc:
            raise project_refusal(exc) from exc
        return {"skills": [{"name": s.name, "shown": s.shown, "description": s.description} for s in found]}

    @api.post("/api/projects/{project_id}/open")
    async def open_project_folder(project_id: str) -> dict:
        """Shows the project's folder in the file manager: a read of the project store and one
        process started, so it runs on the event loop with the other project routes."""
        try:
            folder = ctx.chats.project_folder(project_id)
        except ProjectError as exc:
            raise project_refusal(exc) from exc
        if ctx.open_folder is None:
            raise refuse(404, "no file manager to open the folder with", "folder.no_viewer")
        try:
            ctx.open_folder(folder)
        except Refusal as exc:
            raise refuse(409, str(exc), exc.code, **exc.params) from exc
        return {"ok": True}

    @api.post("/api/projects/{project_id}/chats")
    async def create_project_chat(project_id: str) -> dict:
        try:
            ctx.chats.projects.get(project_id)
        except ProjectError as exc:
            raise HTTPException(404, str(exc)) from exc
        return ctx.chats.create(project=project_id).model_dump(mode="json")

    @api.post("/api/projects/{project_id}/features")
    async def create_feature(project_id: str, req: FeatureRequest) -> dict:
        try:
            return ctx.chats.new_feature(project_id, req.title, req.details).model_dump(mode="json")
        except ProjectError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.post("/api/projects/{project_id}/split")
    async def split_project(project_id: str, req: SplitRequest) -> dict:
        try:
            made = await ctx.chats.split_project(project_id, req.request)
        except ProjectError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"features": [feature.model_dump(mode="json") for feature in made]}

    @api.patch("/api/features/{feature_id}")
    async def update_feature(feature_id: str, req: FeaturePatch) -> dict:
        try:
            ctx.chats.update_feature(feature_id, req.title, req.details, req.done)
        except ProjectError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"ok": True}

    @api.delete("/api/features/{feature_id}")
    async def delete_feature(feature_id: str) -> dict:
        try:
            ctx.chats.delete_feature(feature_id)
        except ProjectError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"ok": True}

    @api.post("/api/features/{feature_id}/start")
    async def start_feature(feature_id: str, req: StartRequest) -> dict:
        thinking = req.thinking if req.thinking is not None else load_settings(ctx.settings_path).thinking
        try:
            return ctx.chats.start_feature(feature_id, thinking=thinking).view()
        except (ProjectError, ChatError) as exc:
            raise HTTPException(409, str(exc)) from exc

    return api
