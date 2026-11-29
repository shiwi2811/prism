"""Aggregator: merge verified findings into one ranked DraftReview."""
from __future__ import annotations

from prism.domain import (
    Conflict,
    DraftReview,
    Finding,
    MergedFinding,
    ReviewComment,
    Severity,
)
from prism.integrations.claude_client import ClaudeClient, Completion

MERGE_DISTANCE = 3  # findings within this many lines (same file, same category) are duplicates
CONFLICT_DISTANCE = 0  # different agents rating the very same line high vs low

SUMMARY_SYSTEM = ("You write the summary paragraph of a pull request review. Plain text, at most 4 sentences, "
                  "no headings or lists. Mention the most serious problems first. Do not invent issues.")


class Aggregator:
    def __init__(self, claude: ClaudeClient | None = None):
        self.claude = claude
        self.last_completion: Completion | None = None

    # -------------------------------------------------------------- steps
    def group(self, findings: list[Finding]) -> list[MergedFinding]:
        """Merge findings with the same file and category whose lines are within MERGE_DISTANCE."""
        ordered = sorted(findings, key=lambda f: (f.file, f.category, f.line, f.severity.rank))
        merged: list[MergedFinding] = []
        for f in ordered:
            target = next((m for m in merged if m.file == f.file and m.category == f.category
                           and abs(m.line - f.line) <= MERGE_DISTANCE), None)
            if target is None:
                merged.append(MergedFinding(file=f.file, line=f.line, category=f.category, severity=f.severity,
                                            agents=[f.agent], evidence=f.evidence, message=f.message,
                                            tool_refs=[f.tool_ref] if f.tool_ref else []))
                continue
            if f.agent not in target.agents:
                target.agents.append(f.agent)
            if f.tool_ref and f.tool_ref not in target.tool_refs:
                target.tool_refs.append(f.tool_ref)
            if f.severity.rank < target.severity.rank:  # keep the most severe wording and evidence
                target.severity, target.line, target.evidence = f.severity, f.line, f.evidence
                target.message = f.message or target.message
            elif f.message and f.message not in target.message and len(target.message) < 600:
                target.message = f"{target.message} {f.message}".strip()
        return merged

    def sort_by_severity(self, items: list[MergedFinding]) -> list[MergedFinding]:
        return sorted(items, key=lambda m: (m.severity.rank, m.file, m.line))

    def find_conflicts(self, items: list[MergedFinding]) -> list[Conflict]:
        """Reviewers disagree when different agents rate the same lines high vs low."""
        conflicts: list[Conflict] = []
        for i, a in enumerate(items):
            for b in items[i + 1:]:
                if a.file != b.file or abs(a.line - b.line) > CONFLICT_DISTANCE:
                    continue
                if set(a.agents) == set(b.agents):
                    continue
                if {a.severity, b.severity} == {Severity.HIGH, Severity.LOW}:
                    positions = {ag: f"{a.category}/{a.severity.value}" for ag in a.agents}
                    positions.update({ag: f"{b.category}/{b.severity.value}" for ag in b.agents})
                    conflicts.append(Conflict(file=a.file, line=min(a.line, b.line), positions=positions))
        return conflicts

    @staticmethod
    def comment_body(m: MergedFinding) -> str:
        """Every comment shows file, line, severity, evidence and the reporting agents (QA-US-02)."""
        agents = ", ".join(m.agents)
        tools = f" Tool: {', '.join(m.tool_refs)}." if m.tool_refs else ""
        return (f"**[{m.severity.value.upper()}] {m.category.replace('_', ' ')}** ({m.file}:{m.line}, reported by {agents})\n\n"
                f"{m.message}{tools}\n\n```python\n{m.evidence}\n```")

    def summarize(self, draft: DraftReview) -> str:
        counts = {s: sum(1 for m in draft.findings if m.severity == s) for s in Severity}
        base = (f"PRism found {len(draft.findings)} issue(s): {counts[Severity.HIGH]} high, "
                f"{counts[Severity.MEDIUM]} medium, {counts[Severity.LOW]} low.")
        if not draft.findings:
            return "No issues found. Checks run: " + ", ".join(draft.checks_run) + "."
        if self.claude is None:
            return base
        listing = "\n".join(f"- [{m.severity.value}] {m.category} {m.file}:{m.line}: {m.message}" for m in draft.findings[:30])
        try:
            completion = self.claude.complete(SUMMARY_SYSTEM, f"Findings for PR #{draft.pr_number}:\n{listing}", max_tokens=1500)
        except Exception:  # noqa: BLE001 - a summary failure must not lose the review
            return base
        self.last_completion = completion
        text = completion.text.strip()
        return f"{base}\n\n{text}" if text and not completion.refused else base

    # -------------------------------------------------------------- main entry
    def merge(self, findings: list[Finding], draft: DraftReview) -> DraftReview:
        items = self.sort_by_severity(self.group(findings))
        draft.findings = items
        draft.conflicts = self.find_conflicts(items)
        draft.comments = [ReviewComment(file=m.file, line=m.line, body=self.comment_body(m)) for m in items]
        draft.summary = self.summarize(draft)
        if draft.needs_human_decision():
            draft.summary = "Needs human decision: reviewers disagree on at least one line.\n\n" + draft.summary
        if draft.not_reviewed:
            draft.summary += "\n\nNot reviewed (token budget reached): " + ", ".join(draft.not_reviewed)
        return draft
