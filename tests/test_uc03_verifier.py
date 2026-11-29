"""UC-01-03 Verify Finding Evidence (TS-01-03) and QA-PE-02."""
import time

from prism.domain import Finding, Outcome, RejectionReason, ReviewRun, RunStatus
from prism.verification.evidence_verifier import EvidenceVerifier
from tests.conftest import build_stack
from tests.fakes import FakeClaude, pr_from_fixture

SQL = "sql = f\"SELECT id, title, tags FROM notes WHERE tags LIKE '%{tag}%' ORDER BY id DESC\""


def finding(agent="SecurityAgent", file="app/search.py", line=44, evidence=SQL, **kw):
    return Finding(agent=agent, file=file, line=line, category="security", severity="high", evidence=evidence, **kw)


DIFF = pr_from_fixture().diff


def test_correct_finding_is_verified():
    result = EvidenceVerifier().verify_all([finding()], DIFF)
    assert result.outcome == Outcome.PASS
    assert result.verified[0].verified is True and not result.rejected


def test_file_not_in_diff():
    result = EvidenceVerifier().verify_all([finding(file="app/db.py")], DIFF)
    assert result.rejected[0].reason == RejectionReason.FILE_NOT_IN_DIFF
    assert result.rejected[0].reason.value == "file not in diff"


def test_line_outside_hunk():
    result = EvidenceVerifier().verify_all([finding(line=5)], DIFF)
    assert result.rejected[0].reason == RejectionReason.LINE_OUTSIDE_HUNK
    assert result.rejected[0].reason.value == "line outside hunk"


def test_evidence_mismatch():
    result = EvidenceVerifier().verify_all([finding(evidence="cursor.execute(query % tag)")], DIFF)
    assert result.rejected[0].reason == RejectionReason.EVIDENCE_MISMATCH
    assert result.rejected[0].reason.value == "evidence mismatch"


def test_evidence_is_whitespace_insensitive_and_allows_two_lines_of_drift():
    squashed = "sql=f\"SELECT id,title,   tags FROM notes WHERE tags LIKE '%{tag}%' ORDER BY id DESC\""
    v = EvidenceVerifier()
    assert v.verify_all([finding(evidence=squashed)], DIFF).verified
    assert v.verify_all([finding(line=46)], DIFF).verified  # evidence is 2 lines above
    assert v.verify_all([finding(line=44, evidence="+ " + SQL)], DIFF).verified  # copied diff marker is tolerated
    assert not v.verify_all([finding(line=41)], DIFF).verified  # 3 lines away is too far


def test_every_rejection_is_logged_with_its_reason():
    logged = []
    EvidenceVerifier(log=lambda t, d: logged.append((t, d))).verify_all(
        [finding(file="x.py"), finding(line=5), finding(evidence="nope")], DIFF)
    reasons = [d["reason"] for t, d in logged if t == "verifier_rejected"]
    assert reasons == ["file not in diff", "line outside hunk", "evidence mismatch"]


def test_over_half_rejected_gives_revise_for_that_agent_only():
    findings = [finding(), finding(file="x.py"), finding(evidence="nope"),  # SecurityAgent: 2 of 3 rejected
                finding(agent="TestAgent"), finding(agent="TestAgent", file="y.py")]  # TestAgent: 1 of 2 (= 50%, not over)
    result = EvidenceVerifier().verify_all(findings, DIFF)
    assert result.outcome == Outcome.REVISE and result.agents_to_revise == ["SecurityAgent"]
    final = EvidenceVerifier().verify_all(findings, DIFF, final_round=True)
    assert final.outcome == Outcome.ESCALATE


def test_workflow_revise_then_pass(tmp_path):
    claude = FakeClaude({"SecurityAgent": ["hallucinated", "valid"]})
    s = build_stack(tmp_path, claude=claude)
    pr = pr_from_fixture()
    run = ReviewRun(repo=pr.repo, pr_number=1)
    result = s.workflow.run(pr, run)
    assert result.verification.outcome == Outcome.PASS and not result.escalations
    assert "Evidence Verifier rejected" in claude.calls_for("SecurityAgent")[1]["prompt"]
    types = [e.type for e in s.traces.read(run.run_id)]
    assert types.count("verifier_result") == 2 and "revise_request" in types


def test_workflow_retry_fails_again_escalates(tmp_path):
    s = build_stack(tmp_path, claude=FakeClaude({"SecurityAgent": ["hallucinated"]}))
    s.review.start_review(1)
    run = s.runs.list_runs()[0]
    assert run.status == RunStatus.ESCALATED and "Evidence Verifier" in run.escalation_reason


def test_qa_pe_02_thousand_findings_under_two_seconds():
    findings = [finding(line=44 if i % 2 else 5) for i in range(1000)]
    start = time.perf_counter()
    result = EvidenceVerifier().verify_all(findings, DIFF)
    elapsed = time.perf_counter() - start
    assert len(result.verified) + len(result.rejected) == 1000
    assert elapsed < 2.0, f"took {elapsed:.2f}s"
