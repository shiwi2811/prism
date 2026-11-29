"""UC-01-06 View Run Trace (TS-01-06) and FR-13 (every action and handoff logged)."""
import json

from fastapi.testclient import TestClient

from prism.interface.api import create_app


def _run(stack):
    stack.review.start_review(1)
    return stack.runs.list_runs()[0]


def test_trace_has_every_agent_action_and_handoff(stack):
    run = _run(stack)
    resp = stack.trace.get_trace(run.run_id)
    assert resp.error is None
    types = [e.type for e in resp.events]
    for t in ("run_started", "pr_fetched", "split", "chunked", "handoff", "claude_call", "validation",
              "verifier_result", "run_finished"):
        assert t in types, t
    handoff_agents = {e.agent for e in resp.events if e.type == "handoff"}
    assert {"Orchestrator", "SecurityAgent", "MaintainabilityAgent", "TestAgent", "PerformanceAgent", "Aggregator"} <= handoff_agents
    tokens = [e for e in resp.events if e.type == "claude_call"]
    assert all("input_tokens" in e.data and "output_tokens" in e.data for e in tokens)


def test_handoff_contains_full_finding_objects(stack):
    run = _run(stack)
    handoff = next(e for e in stack.trace.get_trace(run.run_id).events
                   if e.type == "handoff" and e.agent == "SecurityAgent")
    f = handoff.data["findings"][0]
    assert {"agent", "file", "line", "category", "severity", "evidence", "tool_ref"} <= set(f)


def test_api_list_runs_trace_and_download_jsonl(stack):
    run = _run(stack)
    client = TestClient(create_app(stack.review, stack.approval, stack.trace))
    assert [r["run_id"] for r in client.get("/runs").json()] == [run.run_id]
    assert client.get(f"/runs/{run.run_id}/trace").json()["events"]
    dl = client.get(f"/runs/{run.run_id}/trace", params={"format": "jsonl"})
    assert dl.status_code == 200 and "attachment" in dl.headers["content-disposition"]
    lines = dl.text.strip().splitlines()
    assert all(json.loads(line)["run_id"] == run.run_id for line in lines)  # valid JSONL


def test_corrupt_trace_falls_back_to_summary(stack):
    run = _run(stack)
    path = stack.traces.path_for(run.run_id)
    path.write_text(path.read_text() + "{this is not json\n")
    resp = stack.trace.get_trace(run.run_id)
    assert resp.events == [] and "corrupt" in resp.error
    assert resp.run.run_id == run.run_id and resp.run.status.value == "AWAITING_APPROVAL"
    client = TestClient(create_app(stack.review, stack.approval, stack.trace))
    body = client.get(f"/runs/{run.run_id}/trace").json()
    assert body["error"] and body["run"]["pr_number"] == 1


def test_missing_trace_file_falls_back_to_summary(stack):
    run = _run(stack)
    stack.traces.path_for(run.run_id).unlink()
    resp = stack.trace.get_trace(run.run_id)
    assert "not found" in resp.error and resp.run.pr_number == 1


def test_viewing_a_trace_changes_nothing(stack):
    run = _run(stack)
    before = (stack.traces.path_for(run.run_id).read_text(), stack.runs.get_run(run.run_id))
    stack.trace.get_trace(run.run_id)
    stack.trace.download(run.run_id)
    assert (stack.traces.path_for(run.run_id).read_text(), stack.runs.get_run(run.run_id)) == before
