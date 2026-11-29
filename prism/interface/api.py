"""FastAPI service (port 8000). Controllers route each request to one service (MVC controller layer).

Run: uvicorn prism.interface.api:app --port 8000
"""
from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel

from prism.domain import DraftReview, Edit, ReviewRun
from prism.persistence.run_repository import NotFound
from prism.services.services import ApprovalService, ReviewService, ServiceError, TraceResponse, TraceService

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


class StartReviewRequest(BaseModel):
    pr_number: int
    repo: str | None = None


class ApproveRequest(BaseModel):
    edits: list[Edit] = []
    settle_conflicts: list[int] = []


class RejectRequest(BaseModel):
    reason: str | None = None


class ReviewController:
    def __init__(self, service: ReviewService):
        self.service = service

    def start(self, body: StartReviewRequest) -> ReviewRun:
        return self.service.start_review(body.pr_number, body.repo)


class ApprovalController:
    def __init__(self, service: ApprovalService):
        self.service = service

    def get_draft(self, draft_id: str) -> DraftReview:
        return self.service.get_draft(draft_id)

    def approve(self, draft_id: str, body: ApproveRequest) -> DraftReview:
        return self.service.approve(draft_id, body.edits, body.settle_conflicts)

    def reject(self, draft_id: str, body: RejectRequest) -> DraftReview:
        return self.service.reject(draft_id, body.reason)


class TraceController:
    def __init__(self, service: TraceService):
        self.service = service

    def list_runs(self) -> list[ReviewRun]:
        return self.service.list_runs()

    def get_run(self, run_id: str) -> ReviewRun:
        return self.service.get_run(run_id)

    def get_trace(self, run_id: str) -> TraceResponse:
        return self.service.get_trace(run_id)

    def download(self, run_id: str) -> str:
        return self.service.download(run_id)


def create_app(review: ReviewService | None = None, approval: ApprovalService | None = None,
               trace: TraceService | None = None) -> FastAPI:
    if review is None or approval is None or trace is None:
        from prism.services.factory import build_services

        services = build_services()
        review, approval, trace = services.review, services.approval, services.trace
    reviews, approvals, traces = ReviewController(review), ApprovalController(approval), TraceController(trace)
    app = FastAPI(title="PRism", version="1.0")

    @app.exception_handler(ServiceError)
    async def _service_error(_request, exc: ServiceError):
        return JSONResponse(status_code=exc.status_code, content={"detail": str(exc)})

    @app.exception_handler(NotFound)
    async def _not_found(_request, exc: NotFound):
        return JSONResponse(status_code=404, content={"detail": f"not found: {exc.args[0]}"})

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/reviews", status_code=202, response_model=ReviewRun)
    def start_review(body: StartReviewRequest):
        return reviews.start(body)

    @app.get("/runs", response_model=list[ReviewRun])
    def list_runs():
        return traces.list_runs()

    @app.get("/runs/{run_id}", response_model=ReviewRun)
    def get_run(run_id: str):
        return traces.get_run(run_id)

    @app.get("/runs/{run_id}/trace")
    def get_trace(run_id: str, format: str = "json"):
        if format == "jsonl":
            try:
                text = traces.download(run_id)
            except FileNotFoundError as exc:
                raise HTTPException(404, str(exc)) from exc
            except Exception as exc:  # TraceError
                raise HTTPException(404, str(exc)) from exc
            return PlainTextResponse(text, media_type="application/x-ndjson",
                                     headers={"Content-Disposition": f"attachment; filename={run_id}.jsonl"})
        return traces.get_trace(run_id)

    @app.get("/drafts/{draft_id}", response_model=DraftReview)
    def get_draft(draft_id: str):
        return approvals.get_draft(draft_id)

    @app.post("/drafts/{draft_id}/approve", response_model=DraftReview)
    def approve(draft_id: str, body: ApproveRequest | None = None):
        return approvals.approve(draft_id, body or ApproveRequest())

    @app.post("/drafts/{draft_id}/reject", response_model=DraftReview)
    def reject(draft_id: str, body: RejectRequest | None = None):
        return approvals.reject(draft_id, body or RejectRequest())

    return app


def __getattr__(name: str):
    # `uvicorn prism.interface.api:app` builds the real app lazily, so importing this module in tests is free.
    if name == "app":
        return create_app()
    raise AttributeError(name)
