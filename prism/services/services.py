"""Service layer: one class per group of use cases (UC-01-01, UC-01-05, UC-01-06)."""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from pydantic import BaseModel

from prism.domain import (
    ApprovalDecision,
    DecisionType,
    DraftReview,
    DraftStatus,
    Edit,
    EditAction,
    ReviewRun,
    RunStatus,
    TraceEvent,
)
from prism.integrations.github_client import GitHubError, GitHubUnavailable, PRNotFound
from prism.orchestration.workflow import ReviewWorkflow, finalize_run
from prism.persistence.redact import redact_text
from prism.persistence.run_repository import NotFound, RunRepository
from prism.persistence.trace_logger import TraceError, TraceLogger

log = logging.getLogger(__name__)


class ServiceError(Exception):
    status_code = 400


class PRNotOpen(ServiceError):
    status_code = 409


class ReviewNotStarted(ServiceError):
    status_code = 503


class ConflictUnsettled(ServiceError):
    status_code = 409


class InvalidDraftState(ServiceError):
    status_code = 409


class PublishFailed(ServiceError):
    status_code = 502


# ============================================================================ UC-01-01
class ReviewService:
    def __init__(self, github, runs: RunRepository, trace: TraceLogger, workflow: ReviewWorkflow,
                 background: bool = True):
        self.github = github
        self.runs = runs
        self.trace = trace
        self.workflow = workflow
        self.background = background
        self.threads: dict[str, threading.Thread] = {}

    def start_review(self, pr_number: int, repo: str | None = None) -> ReviewRun:
        if repo and repo != self.github.full_name:
            raise ServiceError(f"PRism is connected to {self.github.full_name} only (got {repo})")
        try:
            pr = self.github.get_pr(pr_number)
        except PRNotFound as exc:
            raise ServiceError(str(exc)) from exc
        except GitHubUnavailable as exc:
            raise ReviewNotStarted(f"{exc}. No run was created; try again later.") from exc
        except GitHubError as exc:
            raise ReviewNotStarted(str(exc)) from exc
        if pr.state != "open" or pr.merged:
            raise PRNotOpen(f"PR #{pr_number} is {'merged' if pr.merged else pr.state}; no run was created")
        if not pr.files:
            raise PRNotOpen(f"PR #{pr_number} has no changed files; no run was created")
        run = ReviewRun(repo=pr.repo, pr_number=pr.number, head_sha=pr.head_sha)
        self.runs.save_run(run)
        self.trace.emit(run.run_id, "run_started", repo=pr.repo, pr_number=pr.number, title=pr.title,
                        head_sha=pr.head_sha, ci_status=pr.ci_status, files=len(pr.files),
                        github_calls=list(self.github.calls[-10:]) if hasattr(self.github, "calls") else [])
        if self.background:
            thread = threading.Thread(target=self._execute, args=(run, pr), daemon=True, name=f"review-{run.run_id}")
            self.threads[run.run_id] = thread
            thread.start()
        else:
            self._execute(run, pr)
        return run

    def _execute(self, run: ReviewRun, pr) -> None:
        try:
            result = self.workflow.run(pr, run)
            self.runs.save_draft(result.draft)
            finalize_run(run, result)
            self.trace.emit(run.run_id, "run_finished", status=run.status.value, draft_id=run.draft_id,
                            input_tokens=run.input_tokens, output_tokens=run.output_tokens,
                            duration_s=run.duration_s, escalation_reason=run.escalation_reason)
        except Exception as exc:  # noqa: BLE001 - save the run as escalated instead of losing it
            log.exception("review %s failed", run.run_id)
            run.escalate(redact_text(f"workflow error: {exc.__class__.__name__}: {exc}"))
            self.trace.emit(run.run_id, "escalate", reason=run.escalation_reason)
        self.runs.save_run(run)

    def wait(self, run_id: str, timeout: float | None = None) -> None:
        thread = self.threads.get(run_id)
        if thread:
            thread.join(timeout)


# ============================================================================ UC-01-05
class ApprovalService:
    def __init__(self, github, runs: RunRepository, trace: TraceLogger):
        self.github = github
        self.runs = runs
        self.trace = trace

    def get_draft(self, draft_id: str) -> DraftReview:
        return self.runs.get_draft(draft_id)

    def _update_run(self, draft: DraftReview, status: RunStatus) -> None:
        try:
            run = self.runs.get_run(draft.run_id)
        except NotFound:
            return
        run.status = status
        self.runs.save_run(run)

    @staticmethod
    def apply_edits(draft: DraftReview, edits: list[Edit]) -> DraftReview:
        for edit in sorted(edits, key=lambda e: e.comment_index, reverse=True):
            if edit.comment_index >= len(draft.comments):
                raise ServiceError(f"edit refers to comment {edit.comment_index}, but the draft has {len(draft.comments)}")
            if edit.action == EditAction.DELETE:
                draft.comments.pop(edit.comment_index)
                if edit.comment_index < len(draft.findings):
                    draft.findings.pop(edit.comment_index)
            else:
                if not edit.new_body:
                    raise ServiceError("a reword edit needs new_body")
                draft.comments[edit.comment_index].body = edit.new_body
        return draft

    def approve(self, draft_id: str, edits: list[Edit] | None = None, settle_conflicts: list[int] | None = None) -> DraftReview:
        draft = self.runs.get_draft(draft_id)
        if draft.status != DraftStatus.AWAITING_APPROVAL:
            raise InvalidDraftState(f"draft is {draft.status.value}, not awaiting approval")
        edits = edits or []
        for index in settle_conflicts or []:
            if 0 <= index < len(draft.conflicts):
                draft.conflicts[index].settled = True
        self.apply_edits(draft, edits)
        if draft.needs_human_decision():
            self.runs.save_draft(draft)
            raise ConflictUnsettled("approve is disabled until every conflict is settled")
        decision = ApprovalDecision(draft_id=draft_id, type=DecisionType.EDIT_THEN_APPROVE if edits else DecisionType.APPROVE,
                                    edits=edits)
        self.runs.save_decision(decision)
        self.trace.emit(draft.run_id, "approval_decision", agent="Developer", decision=decision.type.value,
                        edits=[e.model_dump(mode="json") for e in edits], settled_conflicts=settle_conflicts or [])
        draft.status = DraftStatus.APPROVED
        try:
            posted = self.github.post_draft_review(draft)
        except GitHubError as exc:
            # The review stays saved; the developer sees the error and can retry (UC-01-05 exception 1).
            draft.status = DraftStatus.AWAITING_APPROVAL
            draft.last_error = redact_text(str(exc))
            self.runs.save_draft(draft)
            self.trace.emit(draft.run_id, "publish_failed", agent="GitHubClient", error=draft.last_error)
            raise PublishFailed(draft.last_error) from exc
        draft.status = DraftStatus.POSTED
        draft.github_review_id = posted.get("id")
        draft.github_review_url = posted.get("url")
        draft.last_error = None
        self.runs.save_draft(draft)
        self._update_run(draft, RunStatus.POSTED)
        self.trace.emit(draft.run_id, "review_posted", agent="GitHubClient", review_id=posted.get("id"),
                        state=posted.get("state"), url=posted.get("url"), comments=len(draft.comments))
        return draft

    def reject(self, draft_id: str, reason: str | None = None) -> DraftReview:
        draft = self.runs.get_draft(draft_id)
        if draft.status != DraftStatus.AWAITING_APPROVAL:
            raise InvalidDraftState(f"draft is {draft.status.value}, not awaiting approval")
        decision = ApprovalDecision(draft_id=draft_id, type=DecisionType.REJECT, reason=reason)
        self.runs.save_decision(decision)
        draft.status = DraftStatus.REJECTED
        self.runs.save_draft(draft)
        self._update_run(draft, RunStatus.REJECTED)
        self.trace.emit(draft.run_id, "approval_decision", agent="Developer", decision="REJECT", reason=reason)
        return draft


# ============================================================================ UC-01-06
class TraceResponse(BaseModel):
    run: ReviewRun
    events: list[TraceEvent] = []
    error: str | None = None


class TraceService:
    def __init__(self, runs: RunRepository, trace: TraceLogger):
        self.runs = runs
        self.trace = trace

    def list_runs(self) -> list[ReviewRun]:
        return self.runs.list_runs()

    def get_run(self, run_id: str) -> ReviewRun:
        return self.runs.get_run(run_id)

    def get_trace(self, run_id: str) -> TraceResponse:
        run = self.runs.get_run(run_id)
        try:
            return TraceResponse(run=run, events=self.trace.read(run_id))
        except TraceError as exc:
            return TraceResponse(run=run, events=[], error=str(exc))

    def download(self, run_id: str) -> str:
        self.runs.get_run(run_id)
        return self.trace.raw(run_id)


ServiceFactory = Callable[[], tuple[ReviewService, ApprovalService, TraceService]]
