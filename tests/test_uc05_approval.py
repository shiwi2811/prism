"""UC-01-05 Approve and Publish Draft Review (TS-01-05)."""
import pytest
from fastapi.testclient import TestClient

from prism.domain import Conflict, DecisionType, DraftStatus, Edit, RunStatus
from prism.interface.api import create_app
from prism.services.services import ConflictUnsettled, PublishFailed
from tests.conftest import build_stack
from tests.fakes import FakeGitHub, expired_token_error


def reviewed(s):
    s.review.start_review(1)
    run = s.runs.list_runs()[0]
    return run, s.runs.get_draft(run.draft_id)


def test_approve_posts_pending_review_with_line_comments(stack):
    run, draft = reviewed(stack)
    assert draft.status == DraftStatus.AWAITING_APPROVAL and draft.comments
    posted = stack.approval.approve(draft.draft_id)
    assert posted.status == DraftStatus.POSTED and posted.github_review_id
    sent = stack.github.posted[0]
    assert [(c.file, c.line) for c in sent.comments] == [(m.file, m.line) for m in draft.findings]
    assert stack.runs.get_run(run.run_id).status == RunStatus.POSTED
    assert stack.runs.decisions_for(draft.draft_id)[0].type == DecisionType.APPROVE
    types = [e.type for e in stack.traces.read(run.run_id)]
    assert "approval_decision" in types and "review_posted" in types


def test_edit_then_approve(stack):
    _, draft = reviewed(stack)
    n = len(draft.comments)
    stack.approval.approve(draft.draft_id, [Edit(comment_index=0, action="reword", new_body="Please use a bound parameter."),
                                            Edit(comment_index=n - 1, action="delete")])
    sent = stack.github.posted[0]
    assert len(sent.comments) == n - 1 and sent.comments[0].body == "Please use a bound parameter."
    assert stack.runs.decisions_for(draft.draft_id)[0].type == DecisionType.EDIT_THEN_APPROVE


def test_reject_posts_nothing_and_is_logged(stack):
    run, draft = reviewed(stack)
    stack.approval.reject(draft.draft_id, "false alarm")
    assert stack.github.posted == []
    assert stack.runs.get_draft(draft.draft_id).status == DraftStatus.REJECTED
    assert stack.runs.get_run(run.run_id).status == RunStatus.REJECTED
    event = [e for e in stack.traces.read(run.run_id) if e.type == "approval_decision"][0]
    assert event.data["decision"] == "REJECT" and event.data["reason"] == "false alarm"


def test_unsettled_conflict_blocks_approve_until_settled(stack):
    _, draft = reviewed(stack)
    draft.conflicts = [Conflict(file="app/search.py", line=44, positions={"SecurityAgent": "security/high", "X": "maintainability/low"})]
    stack.runs.save_draft(draft)
    with pytest.raises(ConflictUnsettled):
        stack.approval.approve(draft.draft_id)
    assert stack.github.posted == []
    client = TestClient(create_app(stack.review, stack.approval, stack.trace))
    assert client.post(f"/drafts/{draft.draft_id}/approve", json={}).status_code == 409
    resp = client.post(f"/drafts/{draft.draft_id}/approve", json={"settle_conflicts": [0]})
    assert resp.status_code == 200 and resp.json()["status"] == "POSTED"


def test_github_error_keeps_draft_saved(tmp_path):
    s = build_stack(tmp_path, github=FakeGitHub(post_error=expired_token_error()))
    run, draft = reviewed(s)
    with pytest.raises(PublishFailed, match="Bad credentials"):
        s.approval.approve(draft.draft_id)
    saved = s.runs.get_draft(draft.draft_id)
    assert saved.status == DraftStatus.AWAITING_APPROVAL and "401" in saved.last_error
    assert saved.findings == draft.findings  # nothing lost
    assert "publish_failed" in [e.type for e in s.traces.read(run.run_id)]
    client = TestClient(create_app(s.review, s.approval, s.trace))
    assert client.post(f"/drafts/{draft.draft_id}/approve").status_code == 502


def test_api_get_draft_approve_reject(stack):
    _, draft = reviewed(stack)
    client = TestClient(create_app(stack.review, stack.approval, stack.trace))
    assert client.get(f"/drafts/{draft.draft_id}").json()["draft_id"] == draft.draft_id
    assert client.post(f"/drafts/{draft.draft_id}/reject", json={"reason": "no"}).json()["status"] == "REJECTED"
    assert client.post(f"/drafts/{draft.draft_id}/approve").status_code == 409  # already decided
    assert client.get("/drafts/draft_missing").status_code == 404
