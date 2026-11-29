"""Domain models shared by every layer (Pydantic schemas from the class diagrams).

The architecture places these classes in several packages (Finding in verification,
Hunk/ReviewRun in orchestration, DraftReview in agents). They live in one module so
that lower layers (integrations, persistence) can return them without importing the
orchestration layer; `prism.verification.finding` re-exports Finding and Severity.
"""
from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Category = Literal["security", "maintainability", "test_quality", "performance"]
CATEGORIES: tuple[str, ...] = ("security", "maintainability", "test_quality", "performance")


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class Severity(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"

    @property
    def rank(self) -> int:
        return {"high": 0, "medium": 1, "low": 2}[self.value]


class Finding(BaseModel):
    """One issue reported by a reviewer agent (validated at every handoff)."""

    agent: str
    file: str = Field(min_length=1)
    line: int = Field(ge=1)
    category: Category
    severity: Severity
    evidence: str = Field(min_length=1, description="Code quoted from the diff")
    message: str = Field(default="", description="Why this is a problem and how to fix it")
    tool_ref: str | None = None
    verified: bool = False

    @field_validator("severity", mode="before")
    @classmethod
    def _lower(cls, v):
        return v.lower() if isinstance(v, str) else v

    @field_validator("file")
    @classmethod
    def _strip_prefix(cls, v: str) -> str:
        v = v.strip()
        return v[2:] if v.startswith(("a/", "b/")) else v


# ----------------------------------------------------------------------------- diff
class HunkLine(BaseModel):
    new_line: int | None  # line number in the new file (None for removed lines)
    text: str
    kind: Literal["+", "-", " "]


class Hunk(BaseModel):
    file: str
    start_line: int  # first line of the hunk in the new file
    end_line: int  # last line of the hunk in the new file
    code: str  # the hunk as it appears in the patch (with +/-/space prefixes)
    lines: list[HunkLine] = []

    def changed_lines(self) -> set[int]:
        return {ln.new_line for ln in self.lines if ln.kind == "+" and ln.new_line}

    def numbered(self) -> str:
        """Hunk text with new-file line numbers, the form shown to agents."""
        out = []
        for ln in self.lines:
            num = f"{ln.new_line:>4}" if ln.new_line else "    "
            out.append(f"{num} {ln.kind} {ln.text}")
        return "\n".join(out)


_HUNK_HEADER = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def parse_patch(file: str, patch: str) -> list[Hunk]:
    """Split one file's unified-diff patch (as GitHub returns it) into Hunks."""
    hunks: list[Hunk] = []
    current: list[str] = []
    lines: list[HunkLine] = []
    new_no = start = 0

    def flush():
        if current:
            numbered = [ln.new_line for ln in lines if ln.new_line]
            end = max(numbered) if numbered else start
            hunks.append(Hunk(file=file, start_line=start, end_line=end, code="\n".join(current), lines=list(lines)))

    for raw in (patch or "").splitlines():
        m = _HUNK_HEADER.match(raw)
        if m:
            flush()
            current, lines = [raw], []
            start = new_no = int(m.group(1))
            continue
        if not current or raw.startswith("\\"):
            continue
        current.append(raw)
        kind, text = (raw[:1] or " "), raw[1:]
        if kind == "-":
            lines.append(HunkLine(new_line=None, text=text, kind="-"))
        else:
            lines.append(HunkLine(new_line=new_no, text=text, kind="+" if kind == "+" else " "))
            new_no += 1
    flush()
    return hunks


class Diff(BaseModel):
    hunks: list[Hunk] = []
    file_contents: dict[str, str] = {}  # new-side file text, when available

    def files(self) -> list[str]:
        return sorted({h.file for h in self.hunks})

    def hunks_for(self, file: str) -> list[Hunk]:
        return [h for h in self.hunks if h.file == file]

    def hunk_at(self, file: str, line: int) -> Hunk | None:
        for h in self.hunks_for(file):
            if h.start_line <= line <= h.end_line:
                return h
        return None

    def line_at(self, file: str, line: int) -> str | None:
        """New-side text of one line, from the hunks or the full file."""
        for h in self.hunks_for(file):
            for ln in h.lines:
                if ln.new_line == line:
                    return ln.text
        content = self.file_contents.get(file)
        if content is not None:
            all_lines = content.splitlines()
            if 1 <= line <= len(all_lines):
                return all_lines[line - 1]
        return None


class ChangedFile(BaseModel):
    filename: str
    status: str
    additions: int = 0
    deletions: int = 0
    patch: str = ""


class PullRequest(BaseModel):
    repo: str
    number: int
    title: str = ""
    body: str = ""
    state: str = "open"
    merged: bool = False
    head_sha: str = ""
    head_ref: str = ""
    base_ref: str = "main"
    files: list[ChangedFile] = []
    ci_status: str = "unknown"
    diff: Diff = Diff()

    @property
    def changed_lines(self) -> int:
        return sum(f.additions + f.deletions for f in self.files)


# ----------------------------------------------------------------------------- tools
class ToolResult(BaseModel):
    tool_name: str
    raw_output: str = ""
    issues: list[dict] = []
    error: str | None = None  # set when the tool crashed or timed out


# ----------------------------------------------------------------------------- verification
class Outcome(str, Enum):
    PASS = "PASS"
    REVISE = "REVISE"
    ESCALATE = "ESCALATE"


class RejectionReason(str, Enum):
    FILE_NOT_IN_DIFF = "file not in diff"
    LINE_OUTSIDE_HUNK = "line outside hunk"
    EVIDENCE_MISMATCH = "evidence mismatch"
    TOOL_NOT_CONFIRMED = "tool not confirmed"


class Rejection(BaseModel):
    finding: Finding
    reason: RejectionReason
    detail: str = ""


class VerificationResult(BaseModel):
    outcome: Outcome
    verified: list[Finding] = []
    rejected: list[Rejection] = []
    agents_to_revise: list[str] = []


# ----------------------------------------------------------------------------- aggregation
class MergedFinding(BaseModel):
    file: str
    line: int
    category: str
    severity: Severity
    agents: list[str]
    evidence: str
    message: str = ""
    tool_refs: list[str] = []


class Conflict(BaseModel):
    file: str
    line: int
    positions: dict[str, str]  # agent -> its position (category/severity)
    settled: bool = False


class ReviewComment(BaseModel):
    file: str
    line: int
    body: str


class DraftStatus(str, Enum):
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    POSTED = "POSTED"


class DraftReview(BaseModel):
    draft_id: str = Field(default_factory=lambda: new_id("draft"))
    run_id: str
    repo: str
    pr_number: int
    head_sha: str = ""
    summary: str = ""
    status: DraftStatus = DraftStatus.AWAITING_APPROVAL
    checks_run: list[str] = []
    findings: list[MergedFinding] = []
    conflicts: list[Conflict] = []
    comments: list[ReviewComment] = []
    not_reviewed: list[str] = []
    escalation_reason: str | None = None
    github_review_id: int | None = None
    github_review_url: str | None = None
    last_error: str | None = None
    created_at: str = Field(default_factory=now_iso)

    def needs_human_decision(self) -> bool:
        return any(not c.settled for c in self.conflicts)


class EditAction(str, Enum):
    DELETE = "delete"
    REWORD = "reword"


class Edit(BaseModel):
    comment_index: int = Field(ge=0)
    action: EditAction
    new_body: str | None = None


class DecisionType(str, Enum):
    APPROVE = "APPROVE"
    EDIT_THEN_APPROVE = "EDIT_THEN_APPROVE"
    REJECT = "REJECT"


class ApprovalDecision(BaseModel):
    draft_id: str
    type: DecisionType
    reason: str | None = None
    edits: list[Edit] = []
    decided_at: str = Field(default_factory=now_iso)


# ----------------------------------------------------------------------------- runs
class RunStatus(str, Enum):
    IN_REVIEW = "IN_REVIEW"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    ESCALATED = "ESCALATED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    POSTED = "POSTED"


class ReviewRun(BaseModel):
    run_id: str = Field(default_factory=lambda: new_id("run"))
    repo: str
    pr_number: int
    status: RunStatus = RunStatus.IN_REVIEW
    head_sha: str = ""
    draft_id: str | None = None
    escalation_reason: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    duration_s: float | None = None
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)

    def escalate(self, reason: str) -> None:
        self.status = RunStatus.ESCALATED
        self.escalation_reason = reason
        self.updated_at = now_iso()


class TraceEvent(BaseModel):
    run_id: str
    ts: str = Field(default_factory=now_iso)
    type: str  # run_started, handoff, tool_call, claude_call, validation, verifier, ...
    agent: str = "orchestrator"
    data: dict = {}
