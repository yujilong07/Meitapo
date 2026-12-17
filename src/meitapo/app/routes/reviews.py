"""Code review: its findings, fixes and the issues made of them."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from meitapo.app.routes.common import AppContext, review_service
from meitapo.review.service import ReviewService
from meitapo.review.source import Mode, SourceError, Target


class ReviewRequest(BaseModel):
    folder: str
    mode: Mode = "working"
    base: str | None = None


class FixDecision(BaseModel):
    approve: bool


def router(ctx: AppContext) -> APIRouter:
    api = APIRouter()

    # -- code review ----------------------------------------------------------------

    def reviews() -> ReviewService:
        return review_service(ctx)

    @api.post("/api/reviews")
    async def start_review(req: ReviewRequest) -> dict:
        try:
            # On the event loop, which owns the review tasks; git runs in a worker thread.
            review = await reviews().start_async(req.folder, Target(mode=req.mode, base=req.base or None))
        except SourceError as exc:
            raise HTTPException(409, str(exc)) from exc
        return review.model_dump(mode="json")

    @api.get("/api/reviews/{review_id}")
    async def get_review(review_id: str) -> dict:
        try:
            return reviews().get(review_id).model_dump(mode="json")
        except SourceError as exc:
            raise HTTPException(404, str(exc)) from exc

    @api.delete("/api/reviews/{review_id}")
    async def delete_review(review_id: str) -> dict:
        reviews().delete(review_id)
        return {"ok": True}

    @api.post("/api/reviews/{review_id}/stop")
    async def stop_review(review_id: str) -> dict:
        reviews().stop(review_id)
        return {"ok": True}

    @api.post("/api/reviews/{review_id}/findings/{finding_id}/fix")
    async def propose_fix(review_id: str, finding_id: str) -> dict:
        try:
            return reviews().propose_fix(review_id, finding_id).model_dump(mode="json")
        except SourceError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.post("/api/reviews/{review_id}/findings/{finding_id}/fix/decision")
    async def decide_fix(review_id: str, finding_id: str, req: FixDecision) -> dict:
        try:
            return reviews().decide_fix(review_id, finding_id, req.approve).model_dump(mode="json")
        except SourceError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.post("/api/reviews/{review_id}/findings/{finding_id}/fix/undo")
    async def undo_fix(review_id: str, finding_id: str) -> dict:
        try:
            return reviews().undo_fix(review_id, finding_id).model_dump(mode="json")
        except SourceError as exc:
            raise HTTPException(409, str(exc)) from exc

    return api
