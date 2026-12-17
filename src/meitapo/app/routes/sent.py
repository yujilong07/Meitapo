"""What went to the model, and what was hidden or kept back (meitapo/tomodel.py, decision 120). Read only."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter

from meitapo import tomodel
from meitapo.app.routes.common import AppContext

MAX_ENTRIES = 500


def router(ctx: AppContext) -> APIRouter:
    api = APIRouter()

    @api.get("/api/sent")
    async def sent(limit: int = 200, only_protected: bool = False) -> dict:
        """The newest notes first. `only_protected`: only those where a secret was hidden or a file kept back."""
        entries = await asyncio.to_thread(tomodel.current().entries, max(1, min(limit, MAX_ENTRIES)), only_protected)
        return {"entries": entries}

    return api
