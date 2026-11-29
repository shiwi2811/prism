"""UC-01-07 Run Evaluation Benchmark (TS-01-07): answer-key hash, scoring math, baseline, harness."""
import hashlib
import json
import shutil
from pathlib import Path

import pytest

from prism.evaluation import cli
from prism.evaluation.benchmark import (
    AnswerKey,
    AnswerKeyChanged,
    BaselineReviewer,
    BenchmarkHarness,
    BenchmarkResult,
    BudgetExceeded,
    Scorer,
    write_report,
)
from prism.orchestration.orchestrator import OutputInvalid
from tests.conftest import build_stack
from tests.fakes import FakeClaude, FakeGitHub, pr_from_fixture

ROOT = Path(__file__).resolve().parent.parent


def make_key(tmp_path, defects):
    path = tmp_path / "answer_key.json"
    path.write_text(json.dumps({"defects": defects}))
    (tmp_path / "answer_key.sha256").write_text(hashlib.sha256(path.read_bytes()).hexdigest() + "  answer_key.json\n")
    return AnswerKey(path, tmp_path / "answer_key.sha256")


KEY_DEFECTS = [
    {"pr_number": 1, "file": "app/search.py", "line_start": 44, "line_end": 45, "category": "security", "description": "sqli"},
    {"pr_number": 1, "file": "app/search.py", "line_start": 41, "line_end": 43, "category": "test_quality", "description": "branch"},
    {"pr_number": 2, "file": "app/b.py", "line_start": 10, "line_end": 10, "category": "performance", "description": "loop"},
]


def test_frozen_repo_answer_key_hash_matches():
    key = AnswerKey(ROOT / "benchmark/answer_key.json", ROOT / "benchmark/answer_key.sha256")
    assert key.verify_hash() and len(key.defects) == 24 and key.pr_numbers() == list(range(1, 21))


def test_hash_mismatch_refuses_to_run(tmp_path):
    key = make_key(tmp_path, KEY_DEFECTS)
    key.path.write_text(key.path.read_text().replace("sqli", "edited after tuning"))
    with pytest.raises(AnswerKeyChanged):
        key.require_frozen()
    s = build_stack(tmp_path)
    harness = BenchmarkHarness(FakeGitHub(), s.claude, s.workflow, BaselineReviewer(s.claude), key, log=lambda *_: None)
    with pytest.raises(AnswerKeyChanged):
        harness.run_all([1])
    assert s.claude.calls == []  # nothing ran, nothing was spent


def test_cli_refuses_when_key_edited(tmp_path, monkeypatch, capsys):
    key_dir = tmp_path / "bench"
    key_dir.mkdir()
    shutil.copy(ROOT / "benchmark/answer_key.json", key_dir / "answer_key.json")
    shutil.copy(ROOT / "benchmark/answer_key.sha256", key_dir / "answer_key.sha256")
    (key_dir / "answer_key.json").write_text((key_dir / "answer_key.json").read_text().replace('"line_start": 44', '"line_start": 43'))
    monkeypatch.setattr(cli, "KEY", key_dir / "answer_key.json")
    monkeypatch.setattr(cli, "KEY_HASH", key_dir / "answer_key.sha256")
    assert cli.main(["run", "--runs", "1"]) == 2
    assert "REFUSED" in capsys.readouterr().err


def test_scorer_math_on_known_example(tmp_path):
    key = make_key(tmp_path, KEY_DEFECTS)
    results = [
        BenchmarkResult(1, "team", 0, findings=[
            {"file": "app/search.py", "line": 44},  # TP (sqli)
            {"file": "app/search.py", "line": 47},  # within 45+3 -> matches sqli again -> duplicate
            {"file": "app/search.py", "line": 20},  # FP
        ], duration_s=10, input_tokens=1_000_000, output_tokens=100_000),
        BenchmarkResult(2, "team", 0, findings=[{"file": "app/b.py", "line": 13}], duration_s=30),  # 10+3 -> TP
        BenchmarkResult(1, "baseline", 0, findings=[{"file": "app/search.py", "line": 38}], duration_s=5),  # 41-3 -> TP (branch)
        BenchmarkResult(2, "baseline", 0, excluded=True, error="API error twice"),
    ]
    report = Scorer().score(results, key)
    team = report["configs"]["team"]
    assert (team["true_positives"], team["false_positives"], team["duplicates"], team["missed_defects"]) == (2, 1, 1, 1)
    assert team["precision"] == round(2 / 3, 3) and team["recall"] == round(2 / 3, 3)
    assert team["recall_by_category"] == {"security": 1.0, "maintainability": None, "test_quality": 0.0, "performance": 1.0}
    assert team["median_review_s"] == 20 and team["max_review_s"] == 30
    assert team["estimated_cost_usd"] == 3.0  # 1M input * $2 + 0.1M output * $10
    base = report["configs"]["baseline"]
    assert (base["true_positives"], base["false_positives"], base["total_defects"]) == (1, 0, 2)
    assert base["recall"] == 0.5 and report["excluded_prs"]["baseline"] == [2]
    paths = write_report(report, tmp_path / "out", {"date": "d", "model": "m", "effort": "e", "temperature_note": "t",
                                                    "prs": 2, "runs": 1, "answer_key_sha256": key.frozen_hash})
    md = paths["md"].read_text()
    assert "| Precision | 0.667 | 1.000 |" in md and "excluded" in md
    assert paths["csv"].read_text().count("\n") == 5


def test_baseline_single_call_same_schema():
    claude = FakeClaude()
    findings, completions = BaselineReviewer(claude).review(pr_from_fixture())
    assert len(claude.calls) == 1 and len(completions) == 1
    assert {f.category for f in findings} == {"security", "maintainability"}
    assert all(f.agent == "BaselineReviewer" and not f.verified for f in findings)
    with pytest.raises(OutputInvalid):
        BaselineReviewer.parse('{"findings": [{"file": "a.py", "line": 1, "category": "style", "severity": "low", "evidence": "x"}]}')


def test_harness_posting_is_off_and_api_error_excludes_after_one_retry(tmp_path):
    key = make_key(tmp_path, KEY_DEFECTS)
    claude = FakeClaude({"BaselineReviewer": [RuntimeError("API down"), RuntimeError("API down")]})
    s = build_stack(tmp_path, claude=claude)
    harness = BenchmarkHarness(FakeGitHub(), claude, s.workflow, BaselineReviewer(claude), key, runs=s.runs, log=lambda *_: None)
    results = harness.run_all([1])
    team = next(r for r in results if r.config == "team")
    base = next(r for r in results if r.config == "baseline")
    assert not team.excluded and team.findings
    assert base.excluded and "API down" in base.error
    assert len(claude.calls_for("BaselineReviewer")) == 2  # one retry, then excluded
    assert s.github.posted == []
    with pytest.raises(RuntimeError, match="disabled during the benchmark"):
        harness.github.post_draft_review(None)
    assert len(s.runs.results_for(harness.bench_id)) == 2


def test_harness_aborts_when_spend_passes_cap(tmp_path):
    key = make_key(tmp_path, KEY_DEFECTS)
    claude = FakeClaude(tokens=(2_000_000, 0))  # $4 per call
    s = build_stack(tmp_path, claude=claude)
    prs = {1: pr_from_fixture(), 2: pr_from_fixture().model_copy(update={"number": 2})}
    harness = BenchmarkHarness(FakeGitHub(prs=prs), claude, s.workflow, BaselineReviewer(claude), key,
                               max_usd=8.0, log=lambda *_: None)
    with pytest.raises(BudgetExceeded):
        harness.run_all([1, 2])
    assert harness.spent_usd > 8.0
