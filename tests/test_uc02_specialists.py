"""UC-01-02 Run Specialist Reviews (TS-01-02), including routing, chunking and tool failures."""
from prism.domain import ReviewRun, RunStatus
from prism.tools.adapters import BanditAdapter, ToolAdapter
from tests.conftest import build_stack
from tests.fakes import FakeClaude, claude_down, pr_from_fixture


def _run(s):
    pr = pr_from_fixture()
    run = ReviewRun(repo=pr.repo, pr_number=1)
    return s.workflow.run(pr, run), run


def _types(s, run):
    return [e.type for e in s.traces.read(run.run_id)]


def test_valid_output_with_real_tools(tmp_path):
    """Main 1-3: hunks routed, Security finding on the SQL line with a Bandit tool_ref, Test finding on the error branch."""
    s = build_stack(tmp_path, real_tools=True)
    result, run = _run(s)
    assert not result.escalations
    by_agent = {f.agent: f for f in result.verified}
    sec = by_agent["SecurityAgent"]
    assert (sec.file, sec.line, sec.tool_ref) == ("app/search.py", 44, "bandit:B608")  # confirmed by Bandit's B608
    test = by_agent["TestAgent"]
    assert (test.file, test.line) == ("app/search.py", 41) and test.tool_ref == "coverage:uncovered"
    events = s.traces.read(run.run_id)
    tool_calls = {(e.agent, e.data["tool"]) for e in events if e.type == "tool_call"}
    assert ("SecurityAgent", "bandit") in tool_calls and ("TestAgent", "pytest-coverage") in tool_calls
    bandit = next(e for e in events if e.type == "tool_call" and e.data["tool"] == "bandit")
    assert any(i["code"] == "B608" and i["line"] == 44 for i in bandit.data["output"])
    # the performance tool_ref is not confirmed by the heuristics, so it is cleared but the finding is kept
    assert by_agent["PerformanceAgent"].tool_ref is None
    assert "verifier_tool_unconfirmed" in _types(s, run)


def test_routing_test_files_go_only_to_test_agent(stack):
    hunks = pr_from_fixture().diff.hunks
    routes = stack.workflow.orchestrator.route(hunks)
    assert {h.file for h in routes["TestAgent"]} >= {"tests/test_search_notes.py", "app/search.py"}
    for agent in ("SecurityAgent", "MaintainabilityAgent", "PerformanceAgent"):
        assert all(not h.file.startswith("tests/") for h in routes[agent])
    assert all(h.file != "README.md" for r in routes.values() for h in r)  # non-Python files are not routed


def test_invalid_output_once_then_revised_and_run_continues(tmp_path):
    claude = FakeClaude({"SecurityAgent": ["invalid", "valid"]})
    s = build_stack(tmp_path, claude=claude)
    result, run = _run(s)
    assert not result.escalations
    assert len(claude.calls_for("SecurityAgent")) == 2
    assert "Schema error" in claude.calls_for("SecurityAgent")[1]["prompt"]
    assert any(f.agent == "SecurityAgent" for f in result.verified)
    events = s.traces.read(run.run_id)
    assert [e.data["valid"] for e in events if e.type == "validation" and e.agent == "SecurityAgent"] == [False, True]
    assert any(e.type == "revise_request" and e.agent == "SecurityAgent" for e in events)


def test_invalid_output_twice_escalates(tmp_path):
    claude = FakeClaude({"SecurityAgent": ["invalid", "bad_schema"]})
    s = build_stack(tmp_path, claude=claude)
    s.review.start_review(1)
    run = s.runs.list_runs()[0]
    assert run.status == RunStatus.ESCALATED
    assert "failed the Finding schema twice" in run.escalation_reason
    draft = s.runs.get_draft(run.draft_id)  # the other agents' verified findings are still saved
    assert draft.escalation_reason and any("TestAgent" in f.agents for f in draft.findings)


def test_claude_outage_escalates_without_losing_the_run(tmp_path):
    s = build_stack(tmp_path, claude=FakeClaude({"PerformanceAgent": [claude_down()]}))
    s.review.start_review(1)
    run = s.runs.list_runs()[0]
    assert run.status == RunStatus.ESCALATED and "Claude API unavailable" in run.escalation_reason
    assert run.draft_id and s.runs.get_draft(run.draft_id)


class CrashingTool(ToolAdapter):
    tool_name = "crashy"

    def _run(self, files, workdir, changed):
        raise RuntimeError("segfault")


def test_tool_crash_agent_reviews_without_it(tmp_path):
    s = build_stack(tmp_path)
    sec = next(a for a in s.workflow.agents if a.name == "SecurityAgent")
    sec.tools = [CrashingTool()]
    result, run = _run(s)
    events = s.traces.read(run.run_id)
    crash = next(e for e in events if e.type == "tool_call" and e.data["tool"] == "crashy")
    assert "crashed" in crash.data["error"]
    assert "unavailable" in s.claude.calls_for("SecurityAgent")[0]["prompt"]
    assert any("crashy (unavailable" in c for c in result.draft.checks_run)


def test_no_workspace_means_tools_unavailable_not_crash(tmp_path):
    from prism.agents.reviewers import SecurityAgent

    results = SecurityAgent(FakeClaude()).run_tools(["app/search.py"], None, {})
    assert results[0].tool_name == "bandit" and results[0].error == "no workspace available"
    assert BanditAdapter().run(["app/missing.py"], tmp_path).raw_output == "no Python files to analyse"


def test_large_diff_is_chunked_and_budget_skips_are_listed(tmp_path):
    s = build_stack(tmp_path, chunk_limit=60, budget=5000)
    result, run = _run(s)
    chunked = next(e for e in s.traces.read(run.run_id) if e.type == "chunked")
    assert max(chunked.data["chunks"].values()) > 1  # split by file and function
    assert result.draft.not_reviewed, "chunks over the run budget must be listed, not silently skipped"
    assert "Not reviewed" in result.draft.summary
    assert result.input_tokens + result.output_tokens <= 5000
