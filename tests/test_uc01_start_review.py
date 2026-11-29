"""UC-01-01 Start PR Review (TS-01-01)."""
import threading

import httpx
import pytest
from fastapi.testclient import TestClient

from prism.domain import RunStatus
from prism.integrations.github_client import GitHubClient, GitHubUnavailable
from prism.interface.api import create_app
from prism.services.services import PRNotOpen, ReviewNotStarted
from tests.conftest import build_stack
from tests.fakes import PR1, FakeGitHub, pr_from_fixture


class BlockingWorkflow:
    """Holds the run in IN_REVIEW until released, so the initial state can be observed."""

    def __init__(self, inner):
        self.inner = inner
        self.release = threading.Event()

    def run(self, pr, run):
        self.release.wait(10)
        return self.inner.run(pr, run)


def test_start_review_open_pr_creates_in_review_run_and_logs_start(tmp_path):
    s = build_stack(tmp_path, background=True)
    blocking = BlockingWorkflow(s.workflow)
    s.review.workflow = blocking
    run = s.review.start_review(1, "shiwi2811/prism-testbed")
    stored = s.runs.get_run(run.run_id)
    assert stored.status == RunStatus.IN_REVIEW
    events = s.traces.read(run.run_id)
    assert events[0].type == "run_started" and events[0].data["pr_number"] == 1
    blocking.release.set()
    s.review.wait(run.run_id, timeout=60)
    assert s.runs.get_run(run.run_id).status == RunStatus.AWAITING_APPROVAL


def test_closed_pr_shows_error_and_creates_no_run(tmp_path):
    s = build_stack(tmp_path, github=FakeGitHub(prs={2: pr_from_fixture(state="closed")}))
    with pytest.raises(PRNotOpen, match="closed"):
        s.review.start_review(2)
    assert s.runs.list_runs() == []


def test_missing_pr_creates_no_run(stack):
    with pytest.raises(Exception, match="not found"):
        stack.review.start_review(99)
    assert stack.runs.list_runs() == []


def _pr_payload():
    return {"title": PR1["title"], "body": "", "state": "open", "merged": False,
            "head": {"sha": PR1["head_sha"], "ref": "feature/search-by-tag"}, "base": {"ref": "main"}}


def _transport(fail_first: int):
    calls = {"n": 0}

    def handler(request: httpx.Request):
        calls["n"] += 1
        if calls["n"] <= fail_first:
            return httpx.Response(503, json={"message": "Service Unavailable"})
        if request.url.path.endswith("/files"):
            return httpx.Response(200, json=PR1["files"])
        if "/status" in request.url.path:
            return httpx.Response(200, json={"state": "pending", "total_count": 0})
        return httpx.Response(200, json=_pr_payload())

    return httpx.MockTransport(handler), calls


def test_github_down_once_is_retried_then_succeeds():
    transport, calls = _transport(fail_first=1)
    gh = GitHubClient("t", "shiwi2811", "prism-testbed", http=httpx.Client(transport=transport), backoff=0)
    pr = gh.get_pr(1)
    assert pr.number == 1 and len(pr.files) == 4
    assert [c["status"] for c in gh.calls[:2]] == [503, 200]  # one retry happened


def test_github_down_twice_notifies_developer_and_creates_no_run(tmp_path):
    transport, calls = _transport(fail_first=100)
    gh = GitHubClient("t", "shiwi2811", "prism-testbed", http=httpx.Client(transport=transport), backoff=0)
    with pytest.raises(GitHubUnavailable):
        gh.get_pr(1)
    assert calls["n"] == 2  # original call + exactly one retry (FR-03)

    s = build_stack(tmp_path, github=FakeGitHub(unavailable=True))
    with pytest.raises(ReviewNotStarted, match="unavailable"):
        s.review.start_review(1)
    assert s.runs.list_runs() == []


def test_api_start_review_endpoints(tmp_path):
    s = build_stack(tmp_path)
    client = TestClient(create_app(s.review, s.approval, s.trace))
    resp = client.post("/reviews", json={"pr_number": 1, "repo": "shiwi2811/prism-testbed"})
    assert resp.status_code == 202  # (IN_REVIEW is checked in the background-thread test above)
    run_id = resp.json()["run_id"]
    assert client.get(f"/runs/{run_id}").json()["status"] == "AWAITING_APPROVAL"

    closed = build_stack(tmp_path / "c", github=FakeGitHub(prs={1: pr_from_fixture(state="closed")}))
    assert TestClient(create_app(closed.review, closed.approval, closed.trace)).post("/reviews", json={"pr_number": 1}).status_code == 409
    down = build_stack(tmp_path / "d", github=FakeGitHub(unavailable=True))
    resp = TestClient(create_app(down.review, down.approval, down.trace)).post("/reviews", json={"pr_number": 1})
    assert resp.status_code == 503 and "unavailable" in resp.json()["detail"]
