"""The model store, and the model that runs."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from meitapo.app.market import ModelMarket
from meitapo.app.routes.common import AppContext, T, refuse
from meitapo.app.runtime import RuntimeBusy
from meitapo.errors import Refusal


class DownloadRequest(BaseModel):
    repo: str
    quant: str


class ImportModelRequest(BaseModel):
    path: str = Field(max_length=4096)


class RemoveModelRequest(BaseModel):
    id: str
    quant: str


# The store's refusals and the HTTP status each answers with.
_MARKET_STATUS = {
    "market.offline": 502, "market.not_found": 404, "market.bad_repo": 400, "market.busy": 409,
    "market.in_use": 409, "market.ollama": 409, "market.preparing": 409, "market.not_installed": 404, "market.no_download": 404, "market.not_ready": 409,
    "market.import_missing": 404, "market.import_parts": 404, "market.other_app": 409,
}  # fmt: skip


class ChooseRequest(BaseModel):
    id: str
    quant: str


def router(ctx: AppContext) -> APIRouter:
    api = APIRouter()

    # -- model store ----------------------------------------------------------------
    # Plain `def`s: they wait on the network or the disk in a worker thread.

    def _market() -> ModelMarket:
        if ctx.market is None:
            raise refuse(404, "no model store", "market.not_ready")
        return ctx.market

    def _store_call(action: Callable[[], T]) -> T:
        try:
            return action()
        except Refusal as exc:
            raise refuse(_MARKET_STATUS.get(exc.code, 400), str(exc), exc.code, **exc.params) from exc

    @api.get("/api/market/recommended")
    def market_recommended() -> dict:
        return {"offers": _store_call(lambda: _market().recommended())}

    @api.get("/api/market/installed")
    def market_installed() -> dict:
        return {"offers": _store_call(lambda: _market().installed())}

    @api.get("/api/market/search")
    def market_search(q: str = "") -> dict:
        return {"results": _store_call(lambda: _market().search(q[:100]))}

    @api.get("/api/market/offer")
    def market_offer(repo: str) -> dict:
        return {"offer": _store_call(lambda: _market().offer(repo))}

    @api.post("/api/market/downloads")
    def market_download(req: DownloadRequest) -> dict:
        started = _store_call(lambda: _market().download(req.repo, req.quant))
        return {"download": started.model_dump(mode="json")}

    @api.post("/api/market/downloads/{download_id}/cancel")
    def market_cancel(download_id: str) -> dict:
        _store_call(lambda: _market().cancel(download_id))
        return {"ok": True}

    @api.post("/api/pick-model")
    def pick_model() -> dict:
        """The window's dialog for a .gguf file (a plain `def`, as for folders)."""
        if ctx.pick_model is None:
            raise refuse(404, "no window to show a file dialog in", "folder.no_dialog")
        return {"path": ctx.pick_model()}

    @api.post("/api/market/import")
    def market_import(req: ImportModelRequest) -> dict:
        return {"offer": _store_call(lambda: _market().import_file(req.path))}

    @api.post("/api/market/remove")
    def market_remove(req: RemoveModelRequest) -> dict:
        _store_call(lambda: _market().remove(req.id, req.quant))
        return {"ok": True}

    # -- model runtime ------------------------------------------------------------

    @api.post("/api/runtime/choose")
    def choose(req: ChooseRequest) -> dict:
        try:
            ctx.runtime.choose(req.id, req.quant)
        except RuntimeBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @api.post("/api/runtime/try-cuda")
    def try_cuda() -> dict:
        try:
            ctx.runtime.try_cuda()
        except RuntimeBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @api.post("/api/runtime/restart")
    def restart() -> dict:
        """Plan and launch the model again, so changed settings apply. Never under a task:
        restarting would cut its answer off."""
        if any(task.active for task in ctx.chats.tasks.tasks):
            raise refuse(409, "a task is running or queued; restart when it is done", "model.restart_busy")
        try:
            ctx.runtime.start()
        except RuntimeBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @api.post("/api/runtime/retry")
    def retry() -> dict:
        try:
            ctx.runtime.start()
        except RuntimeBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    return api
