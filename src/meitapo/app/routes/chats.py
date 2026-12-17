"""Chats and the tasks sent to them."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from meitapo.app.chat import ChatError
from meitapo.app.routes.common import AppContext
from meitapo.settings import load_settings


class SendRequest(BaseModel):
    text: str
    thinking: bool | None = None  # None: use the saved setting


class DecisionRequest(BaseModel):
    decision: Literal["approve", "reject", "always", "rule"]


class ContractRequest(BaseModel):
    changes: bool
    done_when: list[str] = Field(max_length=6)


class ChatPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(max_length=1000)


def router(ctx: AppContext) -> APIRouter:
    api = APIRouter()

    # -- chats --------------------------------------------------------------------

    @api.post("/api/chats")
    async def create_chat() -> dict:
        return ctx.chats.create().model_dump(mode="json")

    @api.get("/api/chats/{chat_id}")
    async def get_chat(chat_id: str) -> dict:
        try:
            return ctx.chats.get(chat_id).model_dump(mode="json")
        except ChatError as exc:
            raise HTTPException(404, str(exc)) from exc

    @api.patch("/api/chats/{chat_id}")
    async def rename_chat(chat_id: str, req: ChatPatch) -> dict:
        try:
            chat = ctx.chats.rename(chat_id, req.title)
        except ChatError as exc:
            raise HTTPException(404 if exc.code == "chat.missing" else 409, str(exc)) from exc
        return chat.summary()

    @api.delete("/api/chats/{chat_id}")
    async def delete_chat(chat_id: str) -> dict:
        ctx.chats.delete(chat_id)
        return {"ok": True}

    @api.post("/api/chats/{chat_id}/messages")
    async def send(chat_id: str, req: SendRequest) -> dict:
        thinking = req.thinking if req.thinking is not None else load_settings(ctx.settings_path).thinking
        try:
            task = ctx.chats.send(chat_id, req.text, thinking=thinking)
        except ChatError as exc:
            raise HTTPException(409, str(exc)) from exc
        return task.view()

    @api.post("/api/chats/{chat_id}/tools/{call_id}")
    async def decide(chat_id: str, call_id: str, req: DecisionRequest) -> dict:
        try:
            ctx.chats.decide(chat_id, call_id, req.decision)
        except ChatError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @api.post("/api/chats/{chat_id}/contract/{call_id}")
    async def edit_contract(chat_id: str, call_id: str, req: ContractRequest) -> dict:
        try:
            ctx.chats.edit_contract(chat_id, call_id, req.changes, req.done_when)
        except ChatError as exc:
            raise HTTPException(404 if exc.code == "chat.missing" else 409, str(exc)) from exc
        return {"ok": True}

    @api.post("/api/chats/{chat_id}/changes/{change_id}/undo")
    async def undo(chat_id: str, change_id: str) -> dict:
        try:
            ctx.chats.undo(chat_id, change_id)
        except ChatError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @api.post("/api/tasks/{task_id}/cancel")
    async def cancel_task(task_id: str) -> dict:
        try:
            ctx.chats.cancel(task_id)
        except ChatError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"ok": True}

    @api.post("/api/tasks/{task_id}/next")
    async def run_next_task(task_id: str) -> dict:
        try:
            return ctx.chats.run_next(task_id).view()
        except ChatError as exc:
            raise HTTPException(404 if exc.code == "task.missing" else 409, str(exc)) from exc

    @api.post("/api/tasks/{task_id}/resume")
    async def resume_task(task_id: str) -> dict:
        try:
            task = ctx.chats.resume(task_id)
        except ChatError as exc:
            raise HTTPException(404 if exc.code == "task.missing" else 409, str(exc)) from exc
        return task.view()

    @api.post("/api/chats/{chat_id}/stop")
    async def stop(chat_id: str) -> dict:
        ctx.chats.stop(chat_id)
        return {"ok": True}

    return api
