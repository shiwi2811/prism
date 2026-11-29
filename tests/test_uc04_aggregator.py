"""UC-01-04 Aggregate Findings into Draft Review (TS-01-04) and QA-US-02."""
from prism.agents.aggregator import Aggregator
from prism.domain import DraftReview, DraftStatus, Finding
from tests.fakes import FakeClaude


def f(agent, line, category="security", severity="high", file="app/a.py", evidence="x = 1", message="m"):
    return Finding(agent=agent, file=file, line=line, category=category, severity=severity, evidence=evidence, message=message)


def draft():
    return DraftReview(run_id="run_x", repo="o/r", pr_number=1, checks_run=["SecurityAgent: bandit", "TestAgent: pytest-coverage"])


def test_duplicates_merge_and_list_every_agent():
    out = Aggregator().merge([f("SecurityAgent", 10), f("PerformanceAgent", 12)], draft())
    assert len(out.findings) == 1
    assert out.findings[0].agents == ["SecurityAgent", "PerformanceAgent"]
    assert len(out.comments) == 1


def test_different_category_or_far_lines_are_not_merged():
    out = Aggregator().merge([f("A", 10), f("B", 14), f("C", 10, category="performance")], draft())
    assert len(out.findings) == 3


def test_sorted_high_medium_low():
    out = Aggregator().merge([f("A", 1, severity="low"), f("B", 20, severity="high"), f("C", 40, severity="medium")], draft())
    assert [m.severity.value for m in out.findings] == ["high", "medium", "low"]


def test_disagreement_is_a_conflict_needing_human_decision():
    out = Aggregator().merge([f("SecurityAgent", 10, severity="high"),
                              f("MaintainabilityAgent", 10, category="maintainability", severity="low")], draft())
    assert len(out.conflicts) == 1 and out.needs_human_decision()
    assert set(out.conflicts[0].positions) == {"SecurityAgent", "MaintainabilityAgent"}
    assert out.summary.startswith("Needs human decision")


def test_no_findings_says_no_issues_and_lists_checks():
    out = Aggregator(FakeClaude()).merge([], draft())
    assert out.summary.startswith("No issues found")
    assert "SecurityAgent: bandit" in out.summary
    assert out.status == DraftStatus.AWAITING_APPROVAL


def test_summary_uses_one_claude_call():
    claude = FakeClaude()
    out = Aggregator(claude).merge([f("SecurityAgent", 10)], draft())
    assert len(claude.calls_for("Aggregator")) == 1
    assert "SQL injection" in out.summary


def test_every_comment_shows_file_line_severity_evidence_and_agent():
    out = Aggregator().merge([f("SecurityAgent", 10, evidence="eval(x)"), f("TestAgent", 30, category="test_quality", severity="low")], draft())
    for m, c in zip(out.findings, out.comments, strict=True):
        assert f"{m.file}:{m.line}" in c.body and m.severity.value.upper() in c.body
        assert m.evidence in c.body and all(a in c.body for a in m.agents)


def test_different_problems_on_neighbouring_lines_are_not_a_conflict():
    out = Aggregator().merge([f("SecurityAgent", 44, severity="high"),
                              f("PerformanceAgent", 45, category="performance", severity="low")], draft())
    assert out.conflicts == [] and not out.needs_human_decision()
