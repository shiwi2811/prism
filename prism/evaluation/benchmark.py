"""UC-01-07: AnswerKey, BaselineReviewer, Scorer and BenchmarkHarness."""
from __future__ import annotations

import csv
import hashlib
import json
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel

from prism.config import cost_usd
from prism.domain import CATEGORIES, Finding, PullRequest, ReviewRun
from prism.integrations.claude_client import ClaudeClient, Completion
from prism.orchestration.orchestrator import OutputInvalid, extract_findings, to_finding
from prism.orchestration.workflow import ReviewWorkflow
from prism.persistence.run_repository import RunRepository

MATCH_TOLERANCE = 3  # a finding matches a defect if same file and line in [start-3, end+3]


# ============================================================================ answer key
class AnswerKeyChanged(Exception):
    """The answer key no longer matches its frozen SHA-256 hash."""


class Defect(BaseModel):
    pr_number: int
    file: str
    line_start: int
    line_end: int
    category: str
    description: str
    branch: str = ""


class AnswerKey:
    def __init__(self, path: Path, hash_path: Path):
        self.path = Path(path)
        self.hash_path = Path(hash_path)
        self.frozen_hash = self.hash_path.read_text().split()[0] if self.hash_path.exists() else ""
        self._defects: list[Defect] | None = None

    def current_hash(self) -> str:
        return hashlib.sha256(self.path.read_bytes()).hexdigest()

    def verify_hash(self) -> bool:
        return bool(self.frozen_hash) and self.current_hash() == self.frozen_hash

    def require_frozen(self) -> None:
        if not self.verify_hash():
            raise AnswerKeyChanged(f"answer key hash mismatch: expected {self.frozen_hash or '(none)'}, "
                                   f"got {self.current_hash()}. Refusing to run the benchmark.")

    @property
    def defects(self) -> list[Defect]:
        if self._defects is None:
            self._defects = [Defect.model_validate(d) for d in json.loads(self.path.read_text())["defects"]]
        return self._defects

    def for_pr(self, pr_number: int) -> list[Defect]:
        return [d for d in self.defects if d.pr_number == pr_number]

    def pr_numbers(self) -> list[int]:
        return sorted({d.pr_number for d in self.defects})


# ============================================================================ baseline
BASELINE_SYSTEM = """You are a code reviewer for Python pull requests. Review the whole diff for problems in four areas:
security, maintainability, test_quality and performance.

Respond with JSON only, no prose and no code fences, in exactly this shape:
{"findings": [{"file": "<path as shown>", "line": <new-file line number>,
  "category": "security" | "maintainability" | "test_quality" | "performance",
  "severity": "high" | "medium" | "low", "evidence": "<code copied verbatim from that line>",
  "message": "<what is wrong and how to fix it, 1-2 sentences>", "tool_ref": null}]}

Rules:
- Report only problems in lines added by this PR (lines marked "+"). Use the new-file line number printed at the left.
- `evidence` must be the exact source text of the reported line.
- One finding per distinct problem. Do not report style nits.
- If there is nothing worth reporting, return {"findings": []}.
"""


class BaselineReviewer:
    """Single-agent baseline: one Claude call with the whole diff, same model and settings, no tools, no verifier."""

    def __init__(self, claude: ClaudeClient):
        self.claude = claude

    @staticmethod
    def build_prompt(pr: PullRequest) -> str:
        parts = [f"Pull request: {pr.title}", "", "Diff (new-file line numbers on the left):"]
        for h in pr.diff.hunks:
            parts += [f"\n### {h.file} (lines {h.start_line}-{h.end_line})", h.numbered()]
        return "\n".join(parts)

    name = "BaselineReviewer"

    @classmethod
    def parse(cls, text: str) -> list[Finding]:
        """Same JSON contract as the specialists, but the model chooses each finding's category."""
        return [to_finding(item, index, agent=cls.name) for index, item in enumerate(extract_findings(text))]

    def review(self, pr: PullRequest) -> tuple[list[Finding], list[Completion]]:
        prompt = self.build_prompt(pr)
        completions = []
        feedback = ""
        for _attempt in (1, 2):
            completion = self.claude.complete(BASELINE_SYSTEM, prompt + feedback, max_tokens=8000)
            completions.append(completion)
            try:
                if completion.refused:
                    raise OutputInvalid("refusal")
                return self.parse(completion.text), completions
            except OutputInvalid as exc:
                feedback = f"\n\nYour previous answer was not valid: {exc}. Answer again with JSON only."
        return [], completions


# ============================================================================ results & scoring
@dataclass
class BenchmarkResult:
    pr_number: int
    config: str  # "team" or "baseline"
    run_index: int
    findings: list[dict] = field(default_factory=list)
    excluded: bool = False
    error: str | None = None
    duration_s: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    escalated: bool = False
    rejected: list[dict] = field(default_factory=list)  # verifier rejections (team only)

    @property
    def cost(self) -> float:
        return cost_usd(self.input_tokens, self.output_tokens)

    def to_dict(self) -> dict:
        d = self.__dict__.copy()
        d["cost_usd"] = round(self.cost, 4)
        return d


def match_finding(finding: dict, defects: list[Defect]) -> list[Defect]:
    return [d for d in defects if finding["file"] == d.file
            and d.line_start - MATCH_TOLERANCE <= int(finding["line"]) <= d.line_end + MATCH_TOLERANCE]


class Scorer:
    def score_result(self, result: BenchmarkResult, key: AnswerKey) -> dict:
        defects = key.for_pr(result.pr_number)
        detected: dict[int, str] = {}  # defect index -> finding summary
        tp = fp = dup = 0
        labelled = []
        for f in result.findings:
            matches = match_finding(f, defects)
            if not matches:
                fp += 1
                labelled.append({**f, "label": "false_positive"})
                continue
            fresh = [d for d in matches if defects.index(d) not in detected]
            if fresh:
                tp += 1
                detected[defects.index(fresh[0])] = f"{f['file']}:{f['line']}"
                labelled.append({**f, "label": "true_positive", "defect": defects.index(fresh[0])})
            else:
                dup += 1
                labelled.append({**f, "label": "duplicate", "defect": defects.index(matches[0])})
        missed = [i for i in range(len(defects)) if i not in detected]
        return {"tp": tp, "fp": fp, "duplicates": dup, "missed": missed, "detected": sorted(detected),
                "defects": len(defects), "labelled": labelled}

    def score(self, results: list[BenchmarkResult], key: AnswerKey) -> dict:
        report: dict = {"configs": {}, "per_pr": [], "excluded_prs": {}}
        for config in sorted({r.config for r in results}):
            rows = [r for r in results if r.config == config]
            included = [r for r in rows if not r.excluded]
            excluded = sorted({r.pr_number for r in rows if r.excluded})
            report["excluded_prs"][config] = excluded
            tp = fp = dup = missed = total = 0
            cat_total = dict.fromkeys(CATEGORIES, 0)
            cat_found = dict.fromkeys(CATEGORIES, 0)
            for r in included:
                s = self.score_result(r, key)
                defects = key.for_pr(r.pr_number)
                tp, fp, dup = tp + s["tp"], fp + s["fp"], dup + s["duplicates"]
                missed += len(s["missed"])
                total += s["defects"]
                for i, d in enumerate(defects):
                    cat_total[d.category] += 1
                    cat_found[d.category] += int(i in s["detected"])
                report["per_pr"].append({
                    "pr_number": r.pr_number, "config": config, "run_index": r.run_index, "findings": len(r.findings),
                    "tp": s["tp"], "fp": s["fp"], "duplicates": s["duplicates"], "missed": len(s["missed"]),
                    "defects": s["defects"], "duration_s": r.duration_s, "input_tokens": r.input_tokens,
                    "output_tokens": r.output_tokens, "cost_usd": round(r.cost, 4), "escalated": r.escalated,
                    "excluded": False, "labelled": s["labelled"],
                })
            for r in rows:
                if r.excluded:
                    report["per_pr"].append({"pr_number": r.pr_number, "config": config, "run_index": r.run_index,
                                             "excluded": True, "error": r.error})
            times = [r.duration_s for r in included]
            in_tok = sum(r.input_tokens for r in rows)
            out_tok = sum(r.output_tokens for r in rows)
            report["configs"][config] = {
                "prs": len({r.pr_number for r in included}),
                "true_positives": tp, "false_positives": fp, "duplicates": dup, "missed_defects": missed,
                "total_defects": total,
                "precision": round(tp / (tp + fp), 3) if tp + fp else 0.0,
                "recall": round(tp / total, 3) if total else 0.0,
                "recall_by_category": {c: (round(cat_found[c] / cat_total[c], 3) if cat_total[c] else None) for c in CATEGORIES},
                "defects_by_category": cat_total,
                "median_review_s": round(statistics.median(times), 1) if times else None,
                "max_review_s": round(max(times), 1) if times else None,
                "input_tokens": in_tok, "output_tokens": out_tok, "total_tokens": in_tok + out_tok,
                "estimated_cost_usd": round(cost_usd(in_tok, out_tok), 4),
                "escalated_runs": sum(1 for r in included if r.escalated),
            }
        return report


def write_report(report: dict, out_dir: Path, meta: dict) -> dict[str, Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {"json": out_dir / "benchmark_results.json", "csv": out_dir / "benchmark_per_pr.csv",
             "md": out_dir / "benchmark_report.md"}
    paths["json"].write_text(json.dumps({"meta": meta, **report}, indent=2, default=str) + "\n")
    cols = ["pr_number", "config", "run_index", "findings", "tp", "fp", "duplicates", "missed", "defects",
            "duration_s", "input_tokens", "output_tokens", "cost_usd", "escalated", "excluded"]
    with paths["csv"].open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for row in sorted(report["per_pr"], key=lambda r: (r["pr_number"], r["config"])):
            w.writerow(row)
    paths["md"].write_text(render_markdown(report, meta))
    return paths


def render_markdown(report: dict, meta: dict) -> str:
    cfgs = report["configs"]
    names = [c for c in ("team", "baseline") if c in cfgs] + [c for c in cfgs if c not in ("team", "baseline")]
    head = "| Metric | " + " | ".join(names) + " |\n|---|" + "---|" * len(names)
    def row(label, key, fmt="{}"):
        return f"| {label} | " + " | ".join(fmt.format(cfgs[n][key]) if cfgs[n][key] is not None else "n/a" for n in names) + " |"
    lines = [
        "# PRism benchmark report", "",
        f"- Date: {meta.get('date')}", f"- Model: {meta.get('model')} (effort {meta.get('effort')}), temperature: {meta.get('temperature_note')}",
        f"- PRs: {meta.get('prs')}, runs per PR: {meta.get('runs')}, posting to GitHub: off",
        f"- Answer key: `benchmark/answer_key.json`, SHA-256 `{meta.get('answer_key_sha256')}` (verified before the run)",
        f"- Match rule: same file and line within the defect's range +/- {MATCH_TOLERANCE} lines.",
        "- Precision = TP / (TP + FP); duplicates (extra findings on an already-found defect) are counted separately and excluded from both.",
        "- Cost estimate: $2 per million input tokens, $10 per million output tokens (Sonnet 5.5).", "",
        "## Summary", "", head,
        row("PRs scored", "prs"), row("Seeded defects", "total_defects"),
        row("True positives (defects found)", "true_positives"), row("False positives", "false_positives"),
        row("Duplicates", "duplicates"), row("Missed defects", "missed_defects"),
        row("Precision", "precision", "{:.3f}"), row("Recall", "recall", "{:.3f}"),
    ]
    for c in CATEGORIES:
        lines.append(f"| Recall: {c} | " + " | ".join(
            (f"{cfgs[n]['recall_by_category'][c]:.3f}" if cfgs[n]["recall_by_category"][c] is not None else "n/a") for n in names) + " |")
    lines += [
        row("Median review time (s)", "median_review_s"), row("Max review time (s)", "max_review_s"),
        row("Total tokens", "total_tokens"), row("Input tokens", "input_tokens"), row("Output tokens", "output_tokens"),
        row("Estimated cost (USD)", "estimated_cost_usd", "${:.2f}"), row("Escalated runs", "escalated_runs"), "",
        "## Excluded PRs", "",
    ]
    for n in names:
        lines.append(f"- {n}: {report['excluded_prs'].get(n) or 'none'}")
    lines += ["", "## Per PR", "", "| PR | Config | Findings | TP | FP | Dup | Missed/Defects | Time (s) | Cost |", "|---|---|---|---|---|---|---|---|---|"]
    for r in sorted(report["per_pr"], key=lambda r: (r["pr_number"], r["config"])):
        if r.get("excluded"):
            lines.append(f"| #{r['pr_number']} | {r['config']} | excluded: {r.get('error')} | | | | | | |")
        else:
            lines.append(f"| #{r['pr_number']} | {r['config']} | {r['findings']} | {r['tp']} | {r['fp']} | {r['duplicates']} | "
                         f"{r['missed']}/{r['defects']} | {r['duration_s']} | ${r['cost_usd']:.3f} |")
    return "\n".join(lines) + "\n"


# ============================================================================ harness
class BudgetExceeded(Exception):
    pass


class ReadOnlyGitHub:
    """Wraps GitHubClient for the benchmark: reads pass through, posting is impossible."""

    def __init__(self, inner):
        self._inner = inner
        self.full_name = inner.full_name
        self.calls = getattr(inner, "calls", [])

    def get_pr(self, number):
        return self._inner.get_pr(number)

    def download_tree(self, sha, dest_root):
        return self._inner.download_tree(sha, dest_root)

    def post_draft_review(self, review):  # pragma: no cover - guard
        raise RuntimeError("posting to GitHub is disabled during the benchmark")


class BenchmarkHarness:
    def __init__(self, github, claude: ClaudeClient, workflow: ReviewWorkflow, baseline: BaselineReviewer,
                 key: AnswerKey, runs: RunRepository | None = None, runs_per_pr: int = 1,
                 max_usd: float = 8.0, log=print):
        self.github = ReadOnlyGitHub(github)
        self.claude = claude
        self.workflow = workflow
        self.workflow.github = self.github
        self.baseline = baseline
        self.key = key
        self.runs = runs
        self.runs_per_pr = runs_per_pr
        self.max_usd = max_usd
        self.log = log
        self.spent_usd = 0.0
        self.bench_id = f"bench_{int(time.time())}"

    def run_one(self, pr: PullRequest, config: str, run_index: int) -> BenchmarkResult:
        started = time.monotonic()
        if config == "team":
            run = ReviewRun(repo=pr.repo, pr_number=pr.number, head_sha=pr.head_sha)
            out = self.workflow.run(pr, run)
            findings = [{"file": m.file, "line": m.line, "category": m.category, "severity": m.severity.value,
                         "agents": m.agents, "evidence": m.evidence, "message": m.message} for m in out.draft.findings]
            rejected = [{"agent": r.finding.agent, "file": r.finding.file, "line": r.finding.line, "reason": r.reason.value,
                         "evidence": r.finding.evidence} for r in (out.verification.rejected if out.verification else [])]
            return BenchmarkResult(pr.number, config, run_index, findings=findings, duration_s=out.duration_s,
                                   input_tokens=out.input_tokens, output_tokens=out.output_tokens,
                                   escalated=bool(out.escalations), rejected=rejected)
        found, completions = self.baseline.review(pr)
        return BenchmarkResult(pr.number, config, run_index,
                               findings=[{"file": f.file, "line": f.line, "category": f.category, "severity": f.severity.value,
                                          "agents": [f.agent], "evidence": f.evidence, "message": f.message} for f in found],
                               duration_s=round(time.monotonic() - started, 2),
                               input_tokens=sum(c.input_tokens for c in completions),
                               output_tokens=sum(c.output_tokens for c in completions))

    def run_all(self, pr_numbers: list[int], configs: tuple[str, ...] = ("team", "baseline")) -> list[BenchmarkResult]:
        self.key.require_frozen()  # refuses to run if the answer key changed (FR-16)
        results: list[BenchmarkResult] = []
        for number in pr_numbers:
            pr = None
            for attempt in (1, 2):
                try:
                    pr = self.github.get_pr(number)
                    break
                except Exception as exc:  # noqa: BLE001
                    if attempt == 2:
                        self.log(f"PR #{number}: could not fetch ({exc}); excluded")
            for run_index in range(self.runs_per_pr):
                for config in configs:
                    if self.spent_usd > self.max_usd:
                        raise BudgetExceeded(f"spend ${self.spent_usd:.2f} passed MAX_BENCH_USD=${self.max_usd:.2f}")
                    if pr is None:
                        results.append(BenchmarkResult(number, config, run_index, excluded=True, error="PR fetch failed"))
                        continue
                    result = None
                    for attempt in (1, 2):  # one retry, then exclude (UC-01-07 exception 1)
                        try:
                            result = self.run_one(pr, config, run_index)
                            break
                        except Exception as exc:  # noqa: BLE001
                            error = f"{exc.__class__.__name__}: {exc}"
                            self.log(f"PR #{number} {config}: attempt {attempt} failed: {error}")
                    if result is None:
                        result = BenchmarkResult(number, config, run_index, excluded=True, error=error[:300])
                    self.spent_usd += result.cost
                    results.append(result)
                    if self.runs is not None:
                        self.runs.save_result(self.bench_id, result.to_dict())
                    self.log(f"PR #{number:2d} {config:8s} findings={len(result.findings):2d} "
                             f"time={result.duration_s:6.1f}s tokens={result.input_tokens + result.output_tokens:6d} "
                             f"cost=${result.cost:.3f} total=${self.spent_usd:.2f}" + (" EXCLUDED" if result.excluded else ""))
        return results
