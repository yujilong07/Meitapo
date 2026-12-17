"""The preview of what the model built (app/preview.py, decision 101)."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from collections.abc import Callable

from fastapi import APIRouter
from pydantic import BaseModel

from meitapo.agent import sandbox, toolchains
from meitapo.agent.guard import assess as command_risks
from meitapo.app.chat import ChatError
from meitapo.app.preview import Kind as PreviewKind
from meitapo.app.preview import PreviewService, has_page
from meitapo.app.preview import suggest as suggest_preview
from meitapo.app.projects import ProjectError
from meitapo.app.routes.common import AppContext, T, project_refusal, refuse
from meitapo.errors import Refusal
from meitapo.settings import load_settings


class PreviewRequest(BaseModel):
    """What the preview sheet sends when the user presses "start": a static site, or a start command they
    chose (the press is the approval). The service refuses what cannot be started, with a code."""

    kind: PreviewKind
    command: str = ""


class PreviewGuessRequest(BaseModel):
    """`asked`: the user pressed for the model's answer; else the sheet asks as it opens."""

    asked: bool = False


class PreviewFixRequest(BaseModel):
    """The words of the task that fixes a preview, written by the interface in the user's language; the command
    that checks it is the preview's own, never the request's."""

    text: str
    thinking: bool | None = None  # None: use the saved setting


# The preview's refusals: a preview that is not there is 404, a state it is in is 409, what the user chose is 422.
_PREVIEW_STATUS = {
    "preview.unavailable": 404, "preview.unknown": 404,
    "preview.not_running": 409, "preview.running": 409, "preview.too_many": 409,
    "preview.bad_command": 422, "preview.no_folder": 422, "preview.no_page": 422,
}  # fmt: skip


def router(ctx: AppContext) -> APIRouter:
    api = APIRouter()

    # -- The preview of what the model built (app/preview.py, decision 101) --------------------------
    # The page it shows is untrusted code on a port of its own: it has no token, so none of these routes
    # answers it. Starting is the user's press in the sheet.

    def _previews() -> PreviewService:
        if ctx.previews is None:
            raise refuse(404, "no previews here", "preview.unavailable")
        return ctx.previews

    def _preview_call(action: Callable[[], T]) -> T:
        try:
            return action()
        except Refusal as exc:
            raise refuse(_PREVIEW_STATUS.get(exc.code, 409), str(exc), exc.code, **exc.params) from exc

    @api.get("/api/projects/{project_id}/preview")
    async def project_preview(project_id: str) -> dict:
        """What the sheet shows: what the project offers to start, the sandbox a command would run in, and the
        project's preview as it is."""
        previews = _previews()
        try:
            target = await asyncio.to_thread(ctx.chats.preview_target, project_id)
        except ProjectError as exc:
            raise project_refusal(exc) from exc
        offered = await asyncio.to_thread(suggest_preview, target.folder, target.worked)
        current = previews.of_project(project_id)
        return {
            "folder": target.shown,
            "suggestion": offered.model_dump(mode="json"),
            "has_page": await asyncio.to_thread(has_page, target.folder),
            "sandbox": "on" if target.confinement else "off",
            "sandbox_code": target.sandbox_code,
            "samples": [asdict(found) for found in sandbox.samples(target.confinement, target.folder)],
            "preview": current.model_dump(mode="json") if current else None,
        }

    @api.post("/api/projects/{project_id}/preview")
    async def start_preview(project_id: str, req: PreviewRequest) -> dict:
        previews = _previews()
        try:
            target = await asyncio.to_thread(ctx.chats.preview_target, project_id)
        except ProjectError as exc:
            raise project_refusal(exc) from exc
        started = await asyncio.to_thread(
            _preview_call,
            lambda: previews.start(
                project_id=project_id, title=target.title, folder=target.folder, shown=target.shown, kind=req.kind,
                command=req.command, confinement=target.confinement, sandbox_code=target.sandbox_code,
            ),
        )  # fmt: skip
        return started.model_dump(mode="json")

    @api.post("/api/projects/{project_id}/preview/guess")
    async def guess_preview_command(project_id: str, req: PreviewGuessRequest | None = None) -> dict:
        """The command the model reads out of the project's files, for the sheet to offer: nothing runs."""
        _previews()
        try:
            command = await ctx.chats.guess_start(project_id, asked=req is not None and req.asked)
        except ProjectError as exc:
            raise project_refusal(exc) from exc
        except ChatError as exc:
            raise refuse(409, str(exc), exc.code, **exc.params) from exc
        return {"command": command, "risks": list(command_risks(command))}

    @api.get("/api/previews")
    def list_previews() -> dict:
        return {"previews": _previews().views()}

    @api.get("/api/previews/{preview_id}/log")
    def preview_log(preview_id: str) -> dict:
        previews = _previews()
        return _preview_call(lambda: {
            "log": previews.log(preview_id),
            "faults": [fault.model_dump(mode="json") for fault in previews.faults(preview_id)],
        })  # fmt: skip

    @api.get("/api/previews/{preview_id}/report")
    async def preview_report(preview_id: str) -> dict:
        report = await asyncio.to_thread(_preview_call, lambda: _previews().report(preview_id))
        return report.model_dump(mode="json")

    @api.post("/api/previews/{preview_id}/fix")
    async def fix_preview(preview_id: str, req: PreviewFixRequest) -> dict:
        """The user's press of "let the model fix it": a new task of the preview's project (decision 105)."""
        view = _preview_call(lambda: _previews().view(preview_id))
        # What checks the fix is how the preview runs: its command, or a plain server for a folder of pages.
        command = view.command or next(chain.start for chain in toolchains.toolchains() if chain.id == "web")
        thinking = req.thinking if req.thinking is not None else load_settings(ctx.settings_path).thinking
        reported = [f"{f.method} {f.path}" for f in _preview_call(lambda: _previews().faults(preview_id))]
        try:
            chat = ctx.chats.fix_preview(
                view.project_id, req.text, command, ran=bool(view.url), faults=reported, thinking=thinking
            )
        except ProjectError as exc:
            raise project_refusal(exc) from exc
        except ChatError as exc:
            raise refuse(409, str(exc), exc.code, **exc.params) from exc
        return chat.model_dump(mode="json")

    @api.post("/api/previews/{preview_id}/stop")
    async def stop_preview(preview_id: str) -> dict:
        return (await asyncio.to_thread(_preview_call, lambda: _previews().stop(preview_id))).model_dump(mode="json")

    @api.post("/api/previews/{preview_id}/open")
    async def open_preview(preview_id: str) -> dict:
        return (await asyncio.to_thread(_preview_call, lambda: _previews().reopen(preview_id))).model_dump(mode="json")

    @api.delete("/api/previews/{preview_id}")
    def forget_preview(preview_id: str) -> dict:
        _preview_call(lambda: _previews().forget(preview_id))
        return {"ok": True}

    return api
