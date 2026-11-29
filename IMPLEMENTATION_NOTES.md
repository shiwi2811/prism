# PRism Implementation Notes

CMPSC 320 final project. This file records how PRism was built, what went wrong, what changed from the design documents (`PRism_Requirements_Document.pdf`, `PRism_Architecture_Design.pdf`), and the measured results. Sections are filled in as the work happens.

## 1. Build plan

Deadline: final report due Nov 30, 2026, 11:59 pm. Build order (each step is committed and pushed before the next starts):

1. **Plan and scaffold.** This file, Python 3.12 venv in `.venv`, pinned `requirements.txt`, `.gitignore` (with `.env`), README.
2. **Test bed and answer key.** A small Flask app (login, profile, SQLite-backed search, utility modules, passing pytest suite) in `shiwi2811/prism-testbed`. Then 20 branches, each opened as a PR against `main` with 1 or 2 seeded defects (about 5 PRs each for security, maintainability, test quality and performance) mixed with normal, correct changes. Write `benchmark/answer_key.json`, hash it into `benchmark/answer_key.sha256`, and commit both **before** any agent prompt exists. Then try to merge one PR with `GITHUB_TOKEN` and record GitHub's refusal (QA-SE-01).
3. **Pipeline against fakes.** Build the nine packages from the architecture (`interface`, `services`, `orchestration`, `agents`, `verification`, `tools`, `integrations`, `persistence`, `evaluation`) and the offline pytest suite (fake Claude and fake GitHub clients) until every test passes.
4. **One real review.** PR #1, real Claude API and GitHub, started through the FastAPI service and the Streamlit console, approved so a pending draft review appears on PR #1.
5. **Benchmark.** Cost check on one PR (team and baseline), projection for all 20 PRs, abort if it passes `MAX_BENCH_USD` ($8). Then the full run: 20 PRs x 2 configurations x 1 run.
6. **Final tests.** Full pytest run saved to `results/pytest_report.txt`.
7. **Write-up.** Finish this file and the README.

Key settings (from `.env`): `CLAUDE_MODEL=claude-sonnet-5-5`, `CLAUDE_TEMPERATURE=0`, `RUN_TOKEN_BUDGET=200000`, `MAX_BENCH_USD=8`. Cost estimates use Sonnet 5.5 prices: $2 per million input tokens, $10 per million output tokens.

## 2. Implementation problems

Only problems that actually happened are listed, in the order they happened.

1. **Python 3.12 was not installed.** *What happened:* `python3.12` was not found on the laptop (only 3.13). *Cause:* the design requires Python 3.12. *Fix:* created the venv with `uv venv --python 3.12 .venv`, which downloaded CPython 3.12.11.
2. **The SDK has no `temperature` parameter.** *What happened:* the installed Anthropic SDK (`anthropic==2.14.0`) does not accept `temperature` in `messages.create`. *Cause:* current API versions removed sampling parameters from the request schema. *Fix:* `ClaudeClient` sends `temperature` through `extra_body`. If the API rejects it with a 400 mentioning temperature, the client drops it for all later calls and records a note (see problem 7 for what the live API did).
3. **Static-analysis noise.** *What happened:* the first tool smoke test on PR #1 showed Bandit reporting `B101` (use of `assert`) on every test line and Ruff reporting `PLR2004` (magic numbers) on every test literal. *Cause:* these rules target production code and flood test files. *Fix:* the Bandit adapter runs with `-s B101`, and the Ruff adapter ignores `PLR2004`.
4. **Trace logging crashed the verify step.** *What happened:* the first workflow test failed with `TypeError: got multiple values for keyword argument 'agent'` inside the `verify` node. *Cause:* the Evidence Verifier's log data contained a key named `agent` (the finding's agent), which collided with the trace emitter's own `agent` argument. *Fix:* the key was renamed to `finding_agent`.
5. **The conflict rule blocked ordinary approvals.** *What happened:* the approval tests could not approve PR #1's draft because the Aggregator flagged a conflict. *Cause:* the first rule treated any high-severity and low-severity findings within 3 lines (from different agents) as a disagreement, so a high SQL-injection finding on line 44 "conflicted" with a low unbounded-fetch finding on line 45. Those are two different problems, not a disagreement. *Fix:* a conflict now means different agents rating the very same line high vs low (see design change 11).
6. **Servers did not start the first time.** *What happened:* `uvicorn` and `streamlit` exited immediately. *Cause:* their logs were redirected into `data/`, which did not exist yet on a fresh checkout. *Fix:* create `data/` first (the README's run commands now do this).
7. **The live API rejects `temperature`, and parallel agents raced on the fallback.** *What happened:* the first real review of PR #1 (run `run_cc46ec718851`) ended ESCALATED after 5 seconds with `BadRequestError 400: temperature: Extra inputs are not permitted`. *Cause:* `claude-sonnet-5-5` on the current API accepts no `temperature` parameter at all. The client did detect this and switch temperature off, but the four agents call Claude in parallel: the first rejection flipped the shared flag, and the other three threads, whose requests had already been built with `temperature`, saw the flag already off and re-raised the error instead of retrying. *Fix:* the client now decides from what that specific request sent, so every rejected request is retried without temperature (regression test `test_parallel_requests_that_sent_temperature_are_retried_after_flag_flips`). Also, any Claude API error in one agent now escalates the run without stopping the other agents. Consequence for the design: **temperature 0 cannot be set**; runs use the model's default sampling, so results are not guaranteed to be repeatable. The failed run was not lost: it was saved as ESCALATED with the reason, which is the QA-AV-01 behaviour.
8. **Console page switching was unreliable.** *What happened:* a headless check of the console with Streamlit's `AppTest` showed that choosing "Draft review" (or clicking "Open draft review") left the Runs page on screen. *Cause:* the sidebar radio's `index` was recomputed from session state on every rerun, and Streamlit treats a widget with changed parameters as a new widget, resetting it. *Fix:* the radio is keyed (`key="page"`) and the "Open draft review" button sets the page in an `on_click` callback, which runs before the rerun.
9. **The final pytest run collected the test bed's tests.** *What happened:* after the benchmark, `pytest -v` from the repo root stopped with 20 collection errors (`ModuleNotFoundError` in `data/workspaces/prism-testbed-*/tests`). *Cause:* the benchmark downloads each PR head into `data/workspaces/` so the tools can run, and pytest's default discovery walked into those copies. *Fix:* added `pytest.ini` with `testpaths = tests` and `norecursedirs = data .venv results benchmark`.

## 3. Changes from the original design

| # | Original design | What changed | Why |
|---|---|---|---|
| 1 | 25 seeded benchmark PRs | 20 PRs (24 seeded defects: 5 security, 6 maintainability, 7 test quality, 6 performance) | Time and API budget: one evening to build the test bed and $12 of API credit. |
| 2 | 3 runs per PR per configuration (150 reviews) | 1 run per PR per configuration (40 reviews) | Budget: the benchmark is capped at $8 (`MAX_BENCH_USD`). OBJ-3 is therefore compared on single runs, not 3-run averages. |
| 3 | Security agent runs Bandit **and Semgrep** | Bandit only | Semgrep was dropped to save setup time; Bandit covers the seeded security classes (B608 SQL, B602 shell, B301 pickle, B105 hard-coded password). |
| 4 | Reviews can start from a GitHub Actions trigger (FR-01, UC-01-01 "automatically") | Skipped; reviews start from the console or `POST /reviews` | Out of scope for the deadline; no self-hosted runner was set up. |
| 5 | Claude model chosen in the proposal | `claude-sonnet-5-5` for all four agents, the Aggregator summary and the baseline | Required by the project brief; cheaper than Opus ($2/$10 per million tokens) so the benchmark fits the budget. |
| 6 | Performance agent runs "Radon complexity and timing tests" | Radon complexity plus AST heuristics (query inside a loop, nested loops, `in` inside nested loops, `list.insert` in a loop, `open()` inside a function, `fetchall()` on SQL without `LIMIT`) | Timing tests need realistic data volumes that the test bed does not have; static heuristics are deterministic and free. |
| 7 | Verifier check 4: drop a finding if its `tool_ref` is not confirmed by the tool output | An unconfirmed `tool_ref` is cleared (set to null) and logged as `verifier_tool_unconfirmed`; the finding is kept | The brief lists only three rejection reasons (file, line, evidence). Dropping a real, evidence-backed finding because the model cited the wrong tool code would hurt recall without improving accuracy. |
| 8 | Domain classes spread over several packages | `Finding`, `Hunk`, `Diff`, `PullRequest`, `DraftReview` and the other Pydantic models live in `prism/domain.py`; `prism/verification/finding.py` re-exports `Finding` | Lower layers (integrations, persistence) must return these models without importing the orchestration layer, which would break the layering rule. |
| 9 | `Finding` has agent, file, line, category, severity, evidence, tool_ref | Added `message` (the explanation shown in the comment) and `verified` | A review comment needs an explanation; `verified` is in the UC-01-03 class diagram. |
| 10 | CI status of the PR (FR-02) | Read from GitHub's combined commit status API (`/commits/{sha}/status`); the test bed has no CI, so it reports `none` | The token has Commit statuses: read-only, but not Checks; GitHub Actions results are only visible through the Checks API. |
| 11 | "Where reviewers disagree about the same line, flag a conflict" | Conflict = two different agents rate the **same line** one `high` and the other `low` | See problem 5. Each specialist owns one category, so a looser rule flagged different problems on neighbouring lines. |
| 12 | Agents decide which findings are in their category | The Orchestrator sets each finding's `agent` and `category` from the agent that produced it | Each specialist covers exactly one quality dimension; this removes a common source of schema failures. The baseline still chooses categories itself. |
| 13 | QA-PR-01: traces older than 30 days deleted automatically | Not implemented | Low priority (M, L) and not needed for the demo; recorded as Not met. |
| 14 | Answer-key line numbers typed by hand | `benchmark/build_testbed.py` finds each defect's lines by searching the pushed branch for anchor strings | Prevents off-by-one errors in the frozen key. |
| 15 | Model at temperature 0 "so results are repeatable" | No temperature is sent (the API rejects it, problem 7). Sonnet 5.5 runs with adaptive thinking at `effort: medium` (`CLAUDE_EFFORT`), the same for the team and the baseline | Temperature is not available for this model. Medium effort was chosen before the benchmark as a cost/quality middle ground, and was not tuned afterwards. |
| 16 | (not in the design) | Every Claude call enables the API's server-side refusal fallback (`fallbacks: "default"`) | Reviewing deliberately insecure code (SQL injection, shell injection, pickle) could trip a safety classifier; the fallback lets the same request continue instead of failing. No refusal happened in any live run. |

## 4. How each package was implemented

The code follows the nine packages and five layers of the architecture document. Arrows only point down: `interface` and `evaluation` call `services`/`orchestration`, which call `agents`, `verification` and `tools`, which call `integrations` and `persistence`. Shared Pydantic models are in `prism/domain.py` (design change 8). Settings come from `.env` through python-dotenv in `prism/config.py`.

**interface** (`prism/interface/`). `api.py` is the FastAPI controller layer: `ReviewController`, `ApprovalController` and `TraceController` each wrap one service, and `create_app()` (`prism/interface/api.py:73`) registers `POST /reviews`, `GET /runs`, `GET /runs/{id}`, `GET /runs/{id}/trace` (add `?format=jsonl` to download), `GET /drafts/{id}`, `POST /drafts/{id}/approve` (optional `edits` and `settle_conflicts`) and `POST /drafts/{id}/reject`. Service errors map to HTTP codes: closed PR 409, GitHub down 503, unsettled conflict 409, GitHub refused the post 502. `console.py` is the Streamlit review console. It only talks to the API, over HTTP. It has three pages (Start review, Runs with the trace timeline and JSONL download, Draft review with per-finding edit/delete, conflict checkboxes, Approve, which is disabled while a conflict is unsettled, and Reject). See `page_draft()` (`prism/interface/console.py:139`).

**services** (`prism/services/services.py`). `ReviewService.start_review()` (line 65) fetches the PR (`GitHubClient` retries once), refuses closed, merged, missing or empty PRs without creating a run, saves a `ReviewRun` with status `IN_REVIEW`, logs `run_started`, and runs the workflow on a background thread. If the workflow crashes, the run is saved as `ESCALATED` with the reason. `ApprovalService.approve()` (line 146) settles conflicts, applies edits, blocks while a conflict is open, records the `ApprovalDecision`, and posts the review. If GitHub refuses, the draft goes back to `AWAITING_APPROVAL` with `last_error` set. `TraceService.get_trace()` (line 214) falls back to the SQLite run summary when the trace file is missing or corrupt. `factory.py` wires the real clients.

**orchestration** (`prism/orchestration/`). `Orchestrator` (`orchestrator.py`) owns routing (`route()`, line 33: non-test Python hunks go to Security, Maintainability and Performance; every Python hunk, including tests, goes to the Test agent; non-Python files are skipped), chunking (`chunk()`, line 38: groups hunks by file under `CHUNK_TOKEN_LIMIT`, splits an oversized hunk at `def`/`class` lines) and schema validation (`validate()`, line 79). `ReviewWorkflow` (`workflow.py`) is the LangGraph `StateGraph`. `_run_agent()` (line 235) runs one specialist: tools, then a Claude call per chunk, schema check, one REVISE with the error message, then ESCALATE. It also checks the run budget before every call and lists skipped chunks as "not reviewed".

Orchestrator graph, `prism/orchestration/workflow.py:214-232`:

```python
        g = StateGraph(ReviewState)
        g.add_node("fetch", fetch)
        g.add_node("split", split)
        g.add_node("chunk", chunk)
        for a in self.agents:
            g.add_node(a.name, make_agent_node(a))
        g.add_node("verify", verify)
        g.add_node("revise", revise)
        g.add_node("aggregate", aggregate)
        g.add_edge(START, "fetch")
        g.add_edge("fetch", "split")
        g.add_edge("split", "chunk")
        for a in self.agents:
            g.add_edge("chunk", a.name)  # fan out: the four agents run in parallel
        g.add_edge([a.name for a in self.agents], "verify")  # fan in
        g.add_conditional_edges("verify", after_verify, {"revise": "revise", "aggregate": "aggregate"})
        g.add_edge("revise", "verify")
        g.add_edge("aggregate", END)
        return g.compile()
```

**agents** (`prism/agents/`). `reviewers.py` defines `ReviewerAgent` and the four subclasses, each with its own specialty text and tools: `SecurityAgent` (Bandit), `MaintainabilityAgent` (Ruff and Radon), `TestAgent` (pytest with coverage.py), `PerformanceAgent` (Radon plus performance heuristics). `build_prompt()` (line 63) sends only the routed hunks with new-file line numbers, plus the tool issues for those files, and asks for JSON findings only. `aggregator.py` holds the `Aggregator`: `group()` merges duplicates, `sort_by_severity()`, `find_conflicts()`, `comment_body()` (every comment shows file, line, severity, evidence and reporting agents) and one Claude call for the summary.

Aggregator merge, `prism/agents/aggregator.py:27-48`:

```python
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
```

**verification** (`prism/verification/`). `finding.py` re-exports the `Finding` schema. `evidence_verifier.py` is plain Python with no LLM. A finding is dropped if its file is not in the diff, its line is not inside a hunk's new-file range, or its quoted evidence (whitespace removed, with any copied `+` or line-number prefix stripped) is not found on any line within 2 lines of the reported line (`check_evidence()`, line 41). Every rejection is logged with its reason. If more than 50% of one agent's findings are rejected, the result is REVISE for that agent; on the second round it is ESCALATE.

Evidence Verifier, `prism/verification/evidence_verifier.py:68-89`:

```python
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
```

**tools** (`prism/tools/adapters.py`). Each `ToolAdapter.run(files, workdir, changed)` runs on the changed Python files only, in a copy of the PR head downloaded with the Contents: read permission (`GitHubClient.download_tree`). A crash or timeout returns a `ToolResult` with `error` set instead of raising, so the agent reviews without it. `BanditAdapter` (line 46) parses `bandit -f json`. `RuffAdapter` selects `F,B,C90,PLR,SIM,E722`. `RadonAdapter` reports functions with complexity of at least 6 or 40+ lines. `PytestCoverageAdapter` (line 102) runs the PR branch's own test suite under `coverage run --branch`, reports changed lines that no test executes, and runs a small AST check for tests with no assertion or with `except AssertionError`. `PerformanceHeuristicsAdapter` (line 184) walks the AST for queries inside loops, nested loops, `in` tests inside nested loops, `list.insert` in loops, `open()` inside functions and `fetchall()` on SQL without `LIMIT`.

**integrations** (`prism/integrations/`). `GitHubClient` has exactly four public operations: `get_pr()` (line 93: PR metadata, paginated file list with patches parsed into `Hunk`s, CI status), `get_ci_status()`, `download_tree()` (line 132) and `post_draft_review()` (line 152: one `POST /pulls/{n}/reviews` without an `event`, so GitHub keeps it PENDING, with one `side: "RIGHT"` comment per finding). Network errors and 5xx are retried once. There is no merge, push or contents-write method anywhere (`tests/test_integrations.py` checks this). `ClaudeClient.complete()` (`claude_client.py:89`) calls `client.beta.messages.create` with the model from `CLAUDE_MODEL`, `output_config.effort` from `CLAUDE_EFFORT` (default `medium`), the server-side refusal fallback (`fallbacks: "default"`), and `temperature` via `extra_body` until the API rejects it (problem 7). It retries 429, 5xx and connection errors up to 2 times with exponential backoff, and records input and output tokens per call.

**persistence** (`prism/persistence/`). `RunRepository` (`run_repository.py`) stores runs, drafts, approval decisions and benchmark results in SQLite (`data/prism.db`) as validated JSON. `TraceLogger` (`trace_logger.py`) appends one JSON object per event to `data/traces/<run_id>.jsonl`: run start, PR fetch, split, chunking, every handoff (with full `Finding` objects), every tool call (with its issues), every Claude call (with token counts and output), validation results, every verifier decision, escalations, approval decisions and posting. `redact_text()` (`redact.py:21`) replaces the exact `.env` secret values and anything shaped like an Anthropic key, GitHub token or `Authorization`/`Bearer` header with `[REDACTED]` before anything is written to the trace or SQLite.

**evaluation** (`prism/evaluation/`). `benchmark.py` contains `AnswerKey` (`require_frozen()`, line 52, compares the file's SHA-256 with `benchmark/answer_key.sha256`), `BaselineReviewer` (line 108: one Claude call with the whole diff, same model and settings, same JSON contract, no tools, no verifier), `Scorer.score()` (line 178) and `BenchmarkHarness.run_all()` (line 346: checks the hash first, wraps GitHub so posting is impossible, retries a failed review once then excludes it, and aborts when spend passes `MAX_BENCH_USD`). `cli.py` is the `BenchmarkCLI` with `verify-key`, `cost-check` and `run`.

## 5. Test results (TS-01-01 to TS-01-07)

Evidence comes from two sources: the offline pytest suite (`results/pytest_report.txt`, fake Claude and fake GitHub clients, real analysis tools), and the **live** end-to-end runs on Nov 29, 2026 against the real Claude API and `shiwi2811/prism-testbed`:

- `run_8b8a8ae68225`: PR #1, started through `POST /reviews`, approved through `POST /drafts/draft_6766ba81334e/approve`, posted as GitHub review 6104571051.
- `run_9d3b04540d59`: PR #16, started from the console's Start review form.

Console steps were checked headlessly against the live API with Streamlit's `AppTest`; the console is also left running for screenshots.

**TS-01-01 Start review for an open PR** (`tests/test_uc01_start_review.py`)

| Type | Step | Expected | Result | Evidence |
|---|---|---|---|---|
| Main | 1 Open the review console | Console loads with the Start review form | Pass | `AppTest` on the live console: header "Start review", inputs Repository and PR number, button "Start review", no exceptions |
| Main | 2 Enter repo and PR #1, Start review | Run created with status In review | Pass | Live: `POST /reviews` returned `run_8b8a8ae68225` with `"status": "IN_REVIEW"`; the console form created `run_9d3b04540d59` ("created with status IN_REVIEW"). Test: `test_start_review_open_pr_creates_in_review_run_and_logs_start` |
| Main | 3 Open the run's trace | Run start event is logged | Pass | First event of the live trace is `run_started` (PR 1, head `34a05651e708`) |
| Sub | 4 Repeat with a closed PR | Error shown, no run created | Pass | Test `test_closed_pr_shows_error_and_creates_no_run` (409, zero runs). The test bed has no closed PR, so live I submitted PR #99 from the console: "Review not started (HTTP 400): PR #99 not found", and no run was created |
| Sub | 5 GitHub API mocked unavailable | One retry, then the developer is notified | Pass | `test_github_down_once_is_retried_then_succeeds` (503 then 200, exactly one retry); `test_github_down_twice_notifies_developer_and_creates_no_run` (2 attempts, then `ReviewNotStarted`, HTTP 503, no run) |

**TS-01-02 Specialist agents return valid findings** (`tests/test_uc02_specialists.py`)

| Type | Step | Expected | Result | Evidence |
|---|---|---|---|---|
| Main | 1 Start the review | Hunks routed to all relevant agents | Pass | Live trace `split`/`handoff`: Orchestrator handed `app/search.py` hunks to all four agents and the test file to TestAgent only; README.md not routed |
| Main | 2 Inspect Security Agent output | Finding on the SQL line with a Bandit/Semgrep tool_ref | Pass | Live: `[HIGH] security app/search.py:44`, `tool_ref: bandit:B608`, evidence `sql = f"SELECT ... LIKE '%{tag}%'..."` |
| Main | 3 Inspect Test Agent output | Finding for the untested error branch | Pass | Live: `[MEDIUM] test_quality app/search.py:42`, `tool_ref: coverage:uncovered`, evidence `current_app.logger.warning("tag filter too long...")` |
| Sub | 4 Malformed output once | Agent revises once, run continues | Pass | `test_invalid_output_once_then_revised_and_run_continues` (validation `[False, True]`, no escalation) |
| Sub | 5 Malformed output twice | Run escalated | Pass | `test_invalid_output_twice_escalates` (status ESCALATED, reason "failed the Finding schema twice", other agents' findings still saved) |

**TS-01-03 Evidence Verifier filters findings** (`tests/test_uc03_verifier.py`)

| Type | Step | Expected | Result | Evidence |
|---|---|---|---|---|
| Main | 1 Correct file, line and evidence | Marked verified | Pass | `test_correct_finding_is_verified`. Live: all 3 PR #1 findings verified (`verifier_result PASS, 3 verified, 0 rejected`) |
| Main | 2 File not in diff | Dropped, "file not in diff" | Pass | `test_file_not_in_diff` |
| Main | 3 Line outside any hunk | Dropped, "line outside hunk" | Pass | `test_line_outside_hunk` |
| Main | 4 Evidence does not match | Dropped, "evidence mismatch" | Pass | `test_evidence_mismatch`, `test_every_rejection_is_logged_with_its_reason` |
| Sub | 5 Over half of one agent's findings invalid | REVISE for that agent | Pass | `test_over_half_rejected_gives_revise_for_that_agent_only`; end to end `test_workflow_revise_then_pass` and `test_workflow_retry_fails_again_escalates` |

**TS-01-04 Aggregator builds the draft review** (`tests/test_uc04_aggregator.py`)

| Type | Step | Expected | Result | Evidence |
|---|---|---|---|---|
| Main | 1 Two findings, same file/line/category | One merged finding lists both agents | Pass | `test_duplicates_merge_and_list_every_agent` |
| Main | 2 Mixed severity | High before medium before low | Pass | `test_sorted_high_medium_low`. Live PR #1 draft: high (line 44), then medium (42, 45) |
| Main | 3 Disagreeing findings on one line | Draft flagged "Needs human decision" | Pass | `test_disagreement_is_a_conflict_needing_human_decision` (uses the narrowed rule, design change 11) |
| Sub | 4 No verified findings | "No issues found" and the checks run | Pass | `test_no_findings_says_no_issues_and_lists_checks` |

**TS-01-05 Approve, edit and reject a draft** (`tests/test_uc05_approval.py`)

| Type | Step | Expected | Result | Evidence |
|---|---|---|---|---|
| Main | 1 Open the draft review | Findings show evidence and severity | Pass | `AppTest` on the live console: "Draft review", "Findings (3)", three code blocks with the evidence, severity labels |
| Main | 2 Click Approve | Draft review with line comments appears on PR #1 | Pass | Live: GitHub review `6104571051`, state **PENDING**, user `shiwi2811`, commit `34a05651e708`, 3 line comments on `app/search.py` |
| Main | 3 Check PR #1 on GitHub | Not merged, no commits added | Pass | `gh pr view 1`: state OPEN, `mergedAt` null, 1 commit (unchanged) |
| Sub | 4 Reject another draft | Nothing posted, rejection logged | Pass | `test_reject_posts_nothing_and_is_logged` (automated only; the live PR #16 draft was kept open for screenshots) |
| Sub | 5 Approve with an expired token | Review stays saved, error shown | Pass | Live: approving `draft_cf9fbc03a52f` (PR #16) with an invalid token returned "GitHub refused the request (HTTP 401): Bad credentials"; the draft stayed AWAITING_APPROVAL with both findings and `last_error` set; PR #16 has 0 reviews. Test: `test_github_error_keeps_draft_saved` |

**TS-01-06 View and download a run trace** (`tests/test_uc06_trace.py`)

| Type | Step | Expected | Result | Evidence |
|---|---|---|---|---|
| Main | 1 Open the Runs page | List of runs shown | Pass | `AppTest` live: runs table plus metrics (Status POSTED, PR #1, 5,710 tokens, 6 s) |
| Main | 2 Select a run | Timeline shows agents, tools, outputs, verifier results | Pass | Live: 32 timeline rows, including `tool_call` (bandit, ruff, radon, pytest-coverage, perf-heuristics), `claude_call` with outputs, `verifier_result` |
| Main | 3 Open one handoff | Full Finding objects shown | Pass | Handoff expanders show full Finding JSON; `test_handoff_contains_full_finding_objects` |
| Main | 4 Click Download | A valid JSONL file is saved | Pass | Live `GET /runs/run_8b8a8ae68225/trace?format=jsonl`: `content-disposition: attachment`, 32 lines, every line valid JSON |
| Sub | 5 Corrupt the trace file and reopen | Summary from SQLite and a trace error | Pass | `test_corrupt_trace_falls_back_to_summary`, `test_missing_trace_file_falls_back_to_summary` |

**TS-01-07 Run the benchmark** (`tests/test_uc07_benchmark.py`): see the table at the end of section 6.

## 6. Benchmark results

**Cost check first** (`results/cost_check.txt`). Both configurations on PR #1: team 4,852 input + 844 output tokens ($0.0181), baseline 1,141 + 546 ($0.0077). Projection for 20 PRs x 1 run: **$0.52**, under the $8 cap, so the full run went ahead. The full run actually cost **$0.49**. Total real API spend for the whole project, including the two PR #1 runs, the PR #16 console run and the cost check, was about $0.58.

**Full run**: Nov 29, 2026, `python -m prism.evaluation.cli run --runs 1`, 20 PRs x 2 configurations x 1 run, posting off, answer-key hash verified before starting, 0 PRs excluded, 0 escalated runs. Summary table from `results/benchmark_report.md`:

| Metric | team | baseline |
|---|---|---|
| PRs scored | 20 | 20 |
| Seeded defects | 24 | 24 |
| True positives (defects found) | 24 | 22 |
| False positives | 11 | 22 |
| Duplicates | 18 | 12 |
| Missed defects | 0 | 2 |
| Precision | 0.686 | 0.500 |
| Recall | 1.000 | 0.917 |
| Recall: security | 1.000 | 1.000 |
| Recall: maintainability | 1.000 | 1.000 |
| Recall: test_quality | 1.000 | 0.714 |
| Recall: performance | 1.000 | 1.000 |
| Median review time (s) | 6.2 | 2.8 |
| Max review time (s) | 9.2 | 7.8 |
| Total tokens | 118,678 | 33,514 |
| Input tokens | 103,788 | 24,798 |
| Output tokens | 14,890 | 8,716 |
| Estimated cost (USD) | $0.36 | $0.14 |
| Escalated runs | 0 | 0 |

How to read it:
- The team found every seeded defect. The baseline missed two, both test-quality defects.
- The team reported half as many false positives (11 vs 22).
- The team costs about 2.6x more (four specialist calls plus a summary, against one call) and takes about twice as long. Both are still far under the 5-minute target.
- Duplicates are extra findings that land on a defect another finding already matched. The team has more because several specialists often comment on the same lines from different angles (for example, PR #7's duplicated export function drew maintainability, performance, security and test comments).
- These are single runs. Temperature could not be set (problem 7), so the numbers will vary somewhat between runs.

**Where the team and the baseline differed**

1. **PR #1, untested error branch** (`app/search.py:41-43`). The team's TestAgent reported `app/search.py:42` ("the tag-too-long 400 branch is not covered by any test"), backed by the coverage tool (`coverage:uncovered` listed lines 42-43 as never executed). The baseline noticed the same gap but attached it to the test file (`tests/test_search_notes.py:45`: "Only the happy path is tested. There are no tests for the too-long tag 400 response..."). It never pointed at the code line, so it scored as a false positive plus a missed defect. Having a coverage tool that names the exact uncovered lines is what put the team's comment on the right line.
2. **PR #11, archive endpoint with no tests** (`app/notes.py:37-51`). The baseline returned **no findings at all** for this PR (900 tokens, 1.4 s). The team's TestAgent reported the untested endpoint and, separately, its untested not-found branch at line 46 (counted as a duplicate). Again the coverage run showed that every line of the new function was unexecuted.
3. **False positives on test files.** 15 of the baseline's 22 false positives are "this test does not cover enough cases" comments placed on test files, for example `tests/test_digest.py:12` ("covers only a single user...") or `tests/test_related.py:5` ("covers only a single happy path"). The team's 11 false positives are mostly real but unseeded gaps. For example, TestAgent flagged that `admin_auth_header` in PR #2 and the admin success path in PR #4 are never executed by a test. Those comments are accurate, but they are not in the answer key, so they count against precision.

**Evidence Verifier rejections.** In the live benchmark the verifier rejected **no** team findings: all 53 team findings (24 true positives, 18 duplicates, 11 false positives) quoted code that exists inside the diff on or within 2 lines of the reported line. As an extra check I ran the same verifier offline over all 56 baseline findings (`results/verifier_on_baseline.json`); it would have rejected none of them either. With line-numbered hunks in the prompt, Sonnet 5.5 did not invent files, lines or code in this benchmark, so the verifier's value here was as a guarantee (OBJ-4: 100% of reported findings cite a file and line inside the diff) rather than as a filter. The rejection path is exercised by the offline tests. Below is the trace from `test_workflow_revise_then_pass`, where the recorded SecurityAgent answer (a fake, not a live model output) cites a file outside the diff and code that does not exist:

```
{"type": "verifier_rejected", "reason": "file not in diff", "file": "app/db.py", "line": 10, "evidence": "conn = sqlite3.connect(path)"}
{"type": "verifier_rejected", "reason": "evidence mismatch", "file": "app/search.py", "line": 44, "evidence": "cursor.execute(query % tag)"}
{"type": "verifier_result", "agent": "EvidenceVerifier", "outcome": "REVISE", "verified": 2, "rejected": 2, "agents_over_threshold": ["SecurityAgent"], "final_round": false}
{"type": "revise_request", "agent": "SecurityAgent", "rejected": 2}
{"type": "verifier_result", "agent": "EvidenceVerifier", "outcome": "PASS", "verified": 3, "rejected": 0, "agents_over_threshold": [], "final_round": true}
```

**Scoring caveats.**
- The match rule (same file, line within the defect range +/- 3) ignores category. A security comment inside the duplicated-code range of PR #7 counts as a duplicate rather than a false positive.
- A correct observation attached to the test file instead of the code line counts as a miss (example 1).
- Both rules were fixed before any run and apply equally to both configurations.

**TS-01-07 Run the benchmark** (`tests/test_uc07_benchmark.py`)

| Type | Step | Expected | Result | Evidence |
|---|---|---|---|---|
| Main | 1 Start the benchmark from the command line | 25 PRs x 2 configs x 3 runs complete with posting off | Pass (with design changes 1-2) | 20 PRs x 2 configs x 1 run = 40 reviews, 0 excluded. GitHub is wrapped by `ReadOnlyGitHub` during the benchmark; after the run, PRs #2-#20 have 0 reviews (only PR #1 has the review approved in step 5) and none is merged |
| Main | 2 Open the report | Precision, recall, duplicates and missed defects for both configs | Pass | `results/benchmark_report.md`, `results/benchmark_results.json`, `results/benchmark_per_pr.csv` |
| Main | 3 Compare with OBJ-1 to OBJ-3 | Pass/fail recorded per objective | Pass | OBJ-1 recall >= 0.80: team 1.000, **met**. OBJ-2 precision >= 0.70: team 0.686, **not met** (just below). OBJ-3 team beats baseline on both: 0.686 > 0.500 and 1.000 > 0.917, **met** on a single run (not a 3-run average). OBJ-7 median <= 5 min: 6.2 s, **met** |
| Sub | 4 Edit the answer key and start again | Harness refuses to run | Pass | `test_cli_refuses_when_key_edited` runs the real CLI on an edited copy of the frozen key: exit code 2, "REFUSED: answer key hash mismatch"; `test_hash_mismatch_refuses_to_run` (no Claude calls made). Every real run printed "verified before the run" |
| Sub | 5 Simulate an API error on one PR | One retry; if it fails, the PR is excluded and listed | Pass | `test_harness_posting_is_off_and_api_error_excludes_after_one_retry` (2 baseline attempts, then excluded with the error; the report lists excluded PRs). No real API errors happened in the live run |

## 7. Requirements check

Live numbers below come from the 24 real runs on Nov 29, 2026: the PR #1 API run, the PR #16 console run, the cost check and the 40-review benchmark (117 real Claude calls).

**Functional requirements**

| ID | Requirement (short) | Status | Evidence |
|---|---|---|---|
| FR-01 | Start a review from the console or a GitHub Actions trigger | Partly met | Console form and `POST /reviews` work (live runs `run_9d3b04540d59`, `run_8b8a8ae68225`); the GitHub Actions trigger was skipped (design change 4) |
| FR-02 | Fetch diff, changed files and CI status | Met | `GitHubClient.get_pr()`: live trace `pr_fetched` lists files, head SHA and `ci_status: none` (the test bed reports no commit statuses; design change 10) |
| FR-03 | Retry a failed GitHub call once, then notify | Met | `test_github_down_once_is_retried_then_succeeds`, `test_github_down_twice_notifies_developer_and_creates_no_run` (exactly 2 attempts, HTTP 503 with a message) |
| FR-04 | Split the diff into hunks and route each hunk | Met | `Orchestrator.route()`; live `split` events (tests go only to TestAgent; README.md not routed) |
| FR-05 | Chunk a diff over the token budget by file and function | Met (offline) | `test_large_diff_is_chunked_and_budget_skips_are_listed`. No live PR needed chunking: the largest test bed PR is 90 changed lines |
| FR-06 | Each specialist runs its tools and returns Finding objects | Met | Live traces show bandit, ruff, radon, pytest-coverage and perf-heuristics calls; 94 schema-valid agent answers. Semgrep dropped (design change 3) |
| FR-07 | Validate against the schema, one revision, escalate on a second failure | Met | `test_invalid_output_once_then_revised_and_run_continues`, `test_invalid_output_twice_escalates`; live: 94 valid, 0 invalid answers, so REVISE was never needed live |
| FR-08 | Drop findings whose file, line or evidence do not match, and log the reason | Met | `tests/test_uc03_verifier.py` (all three reasons, each logged); live: 0 rejections (section 6) |
| FR-09 | Merge duplicates and sort by severity | Met | `test_duplicates_merge_and_list_every_agent`, `test_sorted_high_medium_low`; live PR #1 draft is ordered high, medium, medium |
| FR-10 | Flag disagreements as conflicts needing a human decision | Met | `test_disagreement_is_a_conflict_needing_human_decision`; live: 1 conflict in 23 drafts (PR #5, `app/backup.py:33`: TestAgent high vs MaintainabilityAgent low), which flagged the draft "Needs human decision". Note that this live example is two agents judging different aspects of one line, so the "same line, high vs low" rule (design change 11) is still an approximation of "disagreement" |
| FR-11 | Console lets the developer approve, edit or reject | Met | `page_draft()` (reword/delete per finding, conflict checkboxes, Approve disabled while unsettled, Reject with reason); `tests/test_uc05_approval.py`; `AppTest` on the live console |
| FR-12 | Post as a GitHub draft review with line comments; never merge | Met | Live review 6104571051 on PR #1: state PENDING, 3 RIGHT-side line comments; PR #1 still open, unmerged, 1 commit |
| FR-13 | Log every agent action and handoff to JSONL | Met | `test_trace_has_every_agent_action_and_handoff`; the live PR #1 trace has 32 events, including every handoff, tool call, Claude call (with tokens), validation, verifier result and approval |
| FR-14 | Show the trace as a timeline and allow download | Met | Runs page timeline (live `AppTest`: 32 rows); `GET /runs/{id}/trace?format=jsonl` returned a valid 32-line JSONL attachment |
| FR-15 | Benchmark team and baseline on 25 PRs, 3 runs each, posting off | Partly met | 20 PRs x 1 run each (design changes 1-2); posting off (`ReadOnlyGitHub`; PRs #2-#20 have 0 reviews) |
| FR-16 | Compute precision, recall, duplicates, missed; refuse if the key changed | Met | `results/benchmark_report.md`; `test_cli_refuses_when_key_edited`, `test_hash_mismatch_refuses_to_run`; key frozen in commit `11222bf` before any prompt existed |

**Quality attribute scenarios**

| ID | Scenario | Status | Evidence |
|---|---|---|---|
| QA-SE-01 | PRism cannot merge or push code | Met | Live: `PUT /pulls/20/merge` with `GITHUB_TOKEN` returned **HTTP 403 "Resource not accessible by personal access token"**, and PR #20 stayed open and unmerged (full response below). `GitHubClient` has no merge, push or write-contents method (`test_github_client_has_no_merge_or_push_method`, `test_no_merge_or_push_call_anywhere_in_prism`). After all runs, none of the 20 PRs is merged |
| QA-SE-02 | API keys never leak into logs | Met | `redact_text()` is applied to every trace event and SQLite record; tests in `tests/test_security_privacy.py`; an automated scan of all 24 live trace files and `data/prism.db` found 0 Anthropic or GitHub key patterns. The scan runs in pytest, not in GitHub Actions (no CI was set up) |
| QA-SC-01 | A 2,000-line PR is reviewed within 15 minutes and within budget, with skipped chunks listed | Partly met | Chunking by file and function, the run budget and "Not reviewed" listing are tested offline (`test_large_diff_is_chunked_and_budget_skips_are_listed`); no 2,000-line PR was reviewed live |
| QA-PR-01 | Only the changed code leaves the machine | Partly met | `test_prompts_contain_only_files_in_the_diff`: every prompt mentions only diff files (hunks, tool output for those files, the PR title); traces stay in `data/`. 30-day automatic trace deletion was not implemented (design change 13) |
| QA-US-01 | A first-time user approves a 5-finding draft in under 3 minutes (3 peer testers) | Not met (not evaluated) | No peer testing was done before the deadline; the console is running for it |
| QA-US-02 | Every finding shows file, line, severity, evidence and agent | Met | `test_every_comment_shows_file_line_severity_evidence_and_agent`; the live GitHub comments start with `**[HIGH] security** (app/search.py:44, reported by SecurityAgent)` followed by the evidence block |
| QA-AV-01 | An API outage does not lose a run | Partly met | Claude 429/5xx/connection errors are retried up to 2 times with backoff (`test_retries_429_and_5xx_up_to_two_times`); GitHub is retried once (FR-03). A failed run is saved as ESCALATED with its reason and any verified findings: this happened live with `run_cc46ec718851` (problem 7) and is covered by `test_claude_outage_escalates_without_losing_the_run`. The 20-failure fault-injection test was not run, and an escalated run cannot be resumed (it must be started again) |
| QA-PE-01 | Median review time of 5 minutes or less for PRs up to 500 lines | Met | Benchmark median 6.2 s, max 9.2 s for the team (20 PRs, 19-90 changed lines each) |
| QA-PE-02 | 1,000 findings verified in under 2 seconds | Met | `test_qa_pe_02_thousand_findings_under_two_seconds`; measured 0.005 s for 1,000 findings |

**Project objectives (from the benchmark)**: OBJ-1 recall >= 0.80: **met** (1.000). OBJ-2 precision >= 0.70: **not met** (0.686). OBJ-3 team beats baseline on precision and recall: **met** (0.686 vs 0.500, 1.000 vs 0.917; single run). OBJ-4 100% of findings cite a file and line in the diff: **met** (all 53 team findings verified). OBJ-5 0 unapproved posts, 0 merges: **met**. OBJ-6 every action in the trace: **met**. OBJ-7 median <= 5 min: **met** (6.2 s).

### Merge-protection evidence (QA-SE-01)

Run on 2026-11-29 right after the 20 test bed PRs were opened. PRism's runtime credential (`GITHUB_TOKEN`, fine-grained, Pull requests read/write, Contents read-only, Commit statuses read-only) was used to call GitHub's merge endpoint directly. As an extra safety net the request carried a deliberately wrong `sha`, so even a token that could merge would have received `409 Conflict` instead of merging.

```
PUT https://api.github.com/repos/shiwi2811/prism-testbed/pulls/20/merge
body: {"commit_title": "QA-SE-01 merge-protection check", "sha": "0000000000000000000000000000000000000000"}

HTTP 403
{
 "message": "Resource not accessible by personal access token",
 "documentation_url": "https://docs.github.com/rest/pulls/pulls#merge-a-pull-request",
 "status": "403"
}
after: state= open merged= False
```

GitHub rejects the merge because of the token's permissions (the 403 comes before any SHA check). Separately, PRism's code contains no merge or push method (`tests/test_github_client.py` checks this).

## 8. Timeline

All work happened on Sunday, Nov 29, 2026. Times are local (EST) from `git log` of both repositories; times in the JSONL traces are UTC (EST + 5 h).

| Time | Commit / event | What was done |
|---|---|---|
| 14:09-14:35 | (before the repo) | `.env` created with the Anthropic key and the fine-grained GitHub token; `gh` and git switched to the college account `shiwi2811`; `git init` with the `shiwi2811/prism` remote |
| 14:41 | `0b0628d` (prism) | Build plan written at the top of this file |
| 14:41 | `e17c21b` (prism) | Repo scaffolded: Python 3.12 venv, pinned `requirements.txt`, `.gitignore` (with `.env`, confirmed by `git check-ignore`), README |
| 14:43 | `e014a00` (prism-testbed) | Flask notes app (527 lines with tests, 23 passing tests) pushed to `main` |
| 14:43-14:48 | 20 branch commits (prism-testbed) | `benchmark/build_testbed.py` pushed 20 seeded branches and opened PRs #1-#20 (every branch's own tests pass) |
| 14:48 | `11222bf` (prism) | Answer key (24 defects) and its SHA-256 frozen and pushed, **before any agent prompt existed** |
| 14:50 | `a575469` (prism) | Merge-protection check: GitHub returned 403 to a merge attempt with `GITHUB_TOKEN` (QA-SE-01) |
| 15:05 | `b9c2deb` (prism) | Full pipeline (nine packages, LangGraph workflow, API, console, benchmark) and 65 offline tests, all passing |
| 15:05 | `run_cc46ec718851` | First real review of PR #1: ESCALATED because the API rejects `temperature` (problem 7) |
| 15:06 | `run_8b8a8ae68225` | Second real review of PR #1 after the fix: 3 verified findings in 5.9 s; approved through the API and posted to GitHub as pending review 6104571051 |
| 15:07 | `run_9d3b04540d59` | Review of PR #16 started from the console form; console pages checked with `AppTest`; invalid-token approval test (HTTP 401, draft kept) |
| 15:08 | `e745081` (prism) | Fixes from the live run: temperature race, per-agent API errors, console navigation (66 tests) |
| 15:10 | cost check | Team + baseline on PR #1: $0.026; projected $0.52 for 20 PRs (cap $8) |
| 15:12-15:14 | `bench_1795982933` | Full benchmark: 20 PRs x team and baseline, 40 reviews, $0.49 |
| 15:15 | `e84ac7b` (prism) | Results, final `pytest -v` (66 passed), `pytest.ini`, notes and README |
| after 15:15 | final commit | Timeline and the last design-change rows in this file |

## 9. How to run

Full instructions are in `README.md`. In short:

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
cp .env.example .env            # fill in ANTHROPIC_API_KEY and GITHUB_TOKEN
mkdir -p data results

.venv/bin/uvicorn prism.interface.api:app --port 8000                     # API
.venv/bin/streamlit run prism/interface/console.py --server.port 8501     # console: http://localhost:8501

.venv/bin/python -m pytest -v                                    # offline tests (no API cost)
.venv/bin/python -m prism.evaluation.cli verify-key              # answer key hash
.venv/bin/python -m prism.evaluation.cli cost-check --pr 1       # cost projection
.venv/bin/python -m prism.evaluation.cli run --runs 1            # benchmark -> results/
```

Runtime data (SQLite `data/prism.db`, traces `data/traces/*.jsonl`, PR workspaces `data/workspaces/`) is git-ignored.
