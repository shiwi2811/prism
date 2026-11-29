"""BenchmarkCLI.

python -m prism.evaluation.cli verify-key
python -m prism.evaluation.cli cost-check --pr 1           # both configs on one PR, project the full run
python -m prism.evaluation.cli run --runs 1 [--prs 1,2,3]  # full benchmark (posting to GitHub is always off)
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from prism.config import ROOT, cost_usd, get_settings
from prism.evaluation.benchmark import (
    AnswerKey,
    AnswerKeyChanged,
    BaselineReviewer,
    BenchmarkHarness,
    BudgetExceeded,
    Scorer,
    write_report,
)
from prism.integrations.claude_client import ClaudeClient
from prism.integrations.github_client import GitHubClient
from prism.orchestration.workflow import ReviewWorkflow
from prism.persistence.run_repository import RunRepository
from prism.persistence.trace_logger import TraceLogger

KEY = ROOT / "benchmark" / "answer_key.json"
KEY_HASH = ROOT / "benchmark" / "answer_key.sha256"
RESULTS = ROOT / "results"


def build_harness(runs_per_pr: int, key: AnswerKey):
    s = get_settings()
    claude = ClaudeClient(s.anthropic_api_key, s.claude_model, s.claude_temperature, s.claude_effort)
    github = GitHubClient(s.github_token, s.github_owner, s.github_repo)
    traces = TraceLogger(s.trace_dir)
    workflow = ReviewWorkflow(claude, traces, github=github, run_token_budget=s.run_token_budget,
                              chunk_token_limit=s.chunk_token_limit, workspace_root=s.workspace_dir)
    harness = BenchmarkHarness(github, claude, workflow, BaselineReviewer(claude), key,
                               runs=RunRepository(s.db_path), runs_per_pr=runs_per_pr, max_usd=s.max_bench_usd)
    return harness, claude, s


def main(args: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="prism.evaluation.cli")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("verify-key")
    cc = sub.add_parser("cost-check")
    cc.add_argument("--pr", type=int, default=1)
    rp = sub.add_parser("run")
    rp.add_argument("--runs", type=int, default=1)
    rp.add_argument("--prs", type=str, default="")
    rp.add_argument("--configs", type=str, default="team,baseline")
    rp.add_argument("--out", type=str, default=str(RESULTS))
    ns = ap.parse_args(args)

    key = AnswerKey(KEY, KEY_HASH)
    try:
        key.require_frozen()
    except AnswerKeyChanged as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    if ns.command == "verify-key":
        print(f"answer key OK: {len(key.defects)} defects in {len(key.pr_numbers())} PRs, sha256 {key.frozen_hash}")
        return 0

    if ns.command == "cost-check":
        harness, claude, s = build_harness(1, key)
        results = harness.run_all([ns.pr])
        total_prs = len(key.pr_numbers())
        print(f"\nCost check on PR #{ns.pr}:")
        projected = 0.0
        for r in results:
            print(f"  {r.config:8s} input={r.input_tokens} output={r.output_tokens} cost=${r.cost:.4f} time={r.duration_s}s"
                  + (f" EXCLUDED ({r.error})" if r.excluded else ""))
            projected += r.cost * total_prs
        spent = sum(r.cost for r in results)
        print(f"  spent now: ${spent:.4f}; projected for {total_prs} PRs x 1 run: ${projected:.2f} (cap ${s.max_bench_usd:.2f})")
        for note in claude.notes:
            print(f"  note: {note}")
        if projected > s.max_bench_usd:
            print("ABORT: projected spend exceeds MAX_BENCH_USD")
            return 3
        print("OK: projected spend is under the cap")
        return 0

    harness, claude, s = build_harness(ns.runs, key)
    prs = [int(p) for p in ns.prs.split(",") if p.strip()] or key.pr_numbers()
    configs = tuple(c.strip() for c in ns.configs.split(",") if c.strip())
    aborted = None
    results = []
    try:
        results = harness.run_all(prs, configs)
    except BudgetExceeded as exc:
        aborted = str(exc)
        print(f"ABORTED: {exc}", file=sys.stderr)
    meta = {
        "date": datetime.now(UTC).isoformat(timespec="seconds"), "bench_id": harness.bench_id,
        "model": s.claude_model, "effort": s.claude_effort, "prs": len(prs), "runs": ns.runs,
        "temperature_note": (f"{s.claude_temperature} requested; " + ("sent" if claude.send_temperature else "rejected by the API, so not sent")),
        "answer_key_sha256": key.frozen_hash, "max_bench_usd": s.max_bench_usd, "aborted": aborted,
        "claude_notes": claude.notes, "actual_spend_usd": round(cost_usd(claude.meter.input_tokens, claude.meter.output_tokens), 4),
    }
    report = Scorer().score(results, key) if results else {"configs": {}, "per_pr": [], "excluded_prs": {}}
    raw_path = Path(ns.out) / "benchmark_raw_results.json"
    Path(ns.out).mkdir(parents=True, exist_ok=True)
    raw_path.write_text(json.dumps([r.to_dict() for r in results], indent=1, default=str))
    if results:
        paths = write_report(report, Path(ns.out), meta)
        for name, p in paths.items():
            print(f"wrote {name}: {p}")
    print(json.dumps({k: {m: v[m] for m in ("precision", "recall", "true_positives", "false_positives", "estimated_cost_usd")}
                      for k, v in report["configs"].items()}, indent=1))
    return 1 if aborted else 0


if __name__ == "__main__":
    sys.exit(main())
