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

## 4. How each package was implemented

_Filled in after step 3._

## 5. Test results (TS-01-01 to TS-01-07)

_Filled in after steps 4 and 6._

## 6. Benchmark results

_Filled in after step 5._

## 7. Requirements check

_Full table filled in at the end._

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

_Filled in at the end from `git log`._

## 9. How to run

_Filled in at the end._
