"""EvidenceVerifier: rule-based checks that keep only findings backed by the real diff (no LLM)."""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable

from prism.domain import (
    Diff,
    Finding,
    Outcome,
    Rejection,
    RejectionReason,
    ToolResult,
    VerificationResult,
)

_WS = re.compile(r"\s+")
_MARKER = re.compile(r"^\s*(\d+\s+)?[+ ]\s?", re.M)  # "+", "  12 + " prefixes copied from the prompt


def normalize(text: str) -> str:
    """Whitespace-insensitive form used for evidence matching."""
    return _WS.sub("", text or "")


class EvidenceVerifier:
    def __init__(self, reject_threshold: float = 0.5, window: int = 2,
                 log: Callable[[str, dict], None] | None = None):
        self.reject_threshold = reject_threshold
        self.window = window
        self._log = log or (lambda _type, _data: None)

    # -------------------------------------------------------------- checks
    def check_file(self, f: Finding, diff: Diff) -> bool:
        return f.file in diff.files()

    def check_line(self, f: Finding, diff: Diff) -> bool:
        return diff.hunk_at(f.file, f.line) is not None

    def check_evidence(self, f: Finding, diff: Diff) -> bool:
        evidence = normalize(_MARKER.sub("", f.evidence))
        if not evidence:
            return False
        lines = [diff.line_at(f.file, n) for n in range(f.line - self.window, f.line + self.window + 1)]
        known = [ln for ln in lines if ln is not None]
        # single-line evidence must sit on one line of the window; multi-line evidence may span the window
        if any(evidence in normalize(ln) for ln in known):
            return True
        return evidence in normalize("".join(known))

    def check_tool(self, f: Finding, results: list[ToolResult]) -> bool:
        """True if the cited tool reported something at (or within 3 lines of) this finding."""
        if not f.tool_ref:
            return True
        ref = f.tool_ref.strip().lower()
        for r in results:
            for issue in r.issues:
                code = str(issue.get("code", "")).lower()
                same_ref = str(issue.get("tool_ref", "")).lower() == ref or bool(code and ref.endswith(":" + code))
                end = issue.get("end_line") or issue.get("line", 0)
                near = issue.get("file") == f.file and issue.get("line", 0) - 3 <= f.line <= end + 3
                if same_ref and near:
                    return True
        return False

    # -------------------------------------------------------------- main entry
    def verify_all(self, findings: list[Finding], diff: Diff, tool_results: list[ToolResult] | None = None,
                   final_round: bool = False) -> VerificationResult:
        tool_results = tool_results or []
        verified: list[Finding] = []
        rejected: list[Rejection] = []
        per_agent_total: dict[str, int] = defaultdict(int)
        per_agent_rejected: dict[str, int] = defaultdict(int)
        files = set(diff.files())

        for f in findings:
            per_agent_total[f.agent] += 1
            reason = None
            if f.file not in files:
                reason = RejectionReason.FILE_NOT_IN_DIFF
            elif not self.check_line(f, diff):
                reason = RejectionReason.LINE_OUTSIDE_HUNK
            elif not self.check_evidence(f, diff):
                reason = RejectionReason.EVIDENCE_MISMATCH
            if reason is not None:
                per_agent_rejected[f.agent] += 1
                rejection = Rejection(finding=f, reason=reason, detail=f"{f.file}:{f.line}")
                rejected.append(rejection)
                self._log("verifier_rejected", {"finding_agent": f.agent, "reason": reason.value,
                                                "finding": f.model_dump(mode="json")})
                continue
            kept = f.model_copy(update={"verified": True})
            if f.tool_ref and not self.check_tool(f, tool_results):
                # Design change: an unconfirmed tool_ref is cleared, not a reason to drop the finding.
                self._log("verifier_tool_unconfirmed", {"finding_agent": f.agent, "tool_ref": f.tool_ref,
                                                        "file": f.file, "line": f.line})
                kept = kept.model_copy(update={"tool_ref": None})
            verified.append(kept)

        over = sorted(a for a, total in per_agent_total.items()
                      if total and per_agent_rejected[a] / total > self.reject_threshold)
        if not over:
            outcome = Outcome.PASS
        else:
            outcome = Outcome.ESCALATE if final_round else Outcome.REVISE
        result = VerificationResult(outcome=outcome, verified=verified, rejected=rejected, agents_to_revise=over)
        self._log("verifier_result", {"outcome": outcome.value, "verified": len(verified), "rejected": len(rejected),
                                      "agents_over_threshold": over, "final_round": final_round})
        return result
