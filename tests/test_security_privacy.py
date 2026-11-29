"""QA-SE-02 (secret redaction) and QA-PR-01 (only changed code leaves the machine)."""
import re

from prism.domain import ReviewRun
from prism.persistence.redact import REDACTED, redact, redact_text
from prism.persistence.run_repository import RunRepository
from prism.persistence.trace_logger import TraceLogger
from tests.conftest import build_stack
from tests.fakes import pr_from_fixture

FAKE_ANTHROPIC = "sk-ant-api03-" + "A1b2C3d4" * 6
FAKE_GH_PAT = "github_pat_11ABCDEFG0" + "x" * 60
FAKE_GHP = "ghp_" + "Z9" * 18
KEY_PATTERNS = re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}|github_pat_[A-Za-z0-9_]{20,}|gh[pousr]_[A-Za-z0-9]{20,}")


def test_redact_text_patterns():
    text = f"key={FAKE_ANTHROPIC} pat {FAKE_GH_PAT} classic {FAKE_GHP} Authorization: Bearer abcdefghijklmnopqrstuvwxyz123456"
    out = redact_text(text)
    assert not KEY_PATTERNS.search(out)
    assert "abcdefghijklmnopqrstuvwxyz123456" not in out
    assert out.count(REDACTED) >= 4


def test_redact_nested_structures_and_exact_secret_values(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "custom-secret-value-123")
    data = {"a": ["ok", {"b": "token custom-secret-value-123"}], "n": 3}
    out = redact(data)
    assert "custom-secret-value-123" not in str(out) and out["n"] == 3


def test_traces_and_sqlite_never_contain_keys(tmp_path):
    traces = TraceLogger(tmp_path / "t")
    traces.emit("run_1", "claude_call", agent="SecurityAgent", output=f"oops {FAKE_ANTHROPIC}",
                headers={"Authorization": f"Bearer {FAKE_GH_PAT}"})
    runs = RunRepository(tmp_path / "db.sqlite")
    run = ReviewRun(repo="o/r", pr_number=1)
    run.escalate(f"GitHub said: bad token {FAKE_GHP}")
    runs.save_run(run)
    assert not KEY_PATTERNS.search(traces.raw("run_1"))
    assert not KEY_PATTERNS.search((tmp_path / "db.sqlite").read_bytes().decode("latin-1"))


def test_full_run_trace_scan_has_no_key_patterns(stack):
    stack.review.start_review(1)
    for path in stack.traces.trace_dir.glob("*.jsonl"):
        assert not KEY_PATTERNS.search(path.read_text())


def test_prompts_contain_only_files_in_the_diff(tmp_path):
    """QA-PR-01: every prompt mentions only files that are part of the diff."""
    s = build_stack(tmp_path, real_tools=True)
    pr = pr_from_fixture()
    result = s.workflow.run(pr, ReviewRun(repo=pr.repo, pr_number=1))
    diff_files = set(pr.diff.files())
    tree_files = {"app/db.py", "app/auth.py", "app/profile.py", "app/notes.py", "app/utils/security.py",
                  "app/utils/validation.py", "app/utils/pagination.py", "tests/conftest.py", "tests/test_auth.py"}
    assert result.prompts
    for prompt in result.prompts + [c["prompt"] for c in s.claude.calls]:
        mentioned = set(re.findall(r"\b(?:app|tests)/[\w/]+\.py\b", prompt))
        assert mentioned <= diff_files, mentioned - diff_files
        assert not mentioned & tree_files
