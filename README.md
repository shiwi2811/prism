# PRism: A Multi-Agent Code Review Team

PRism reviews GitHub pull requests with four specialist Claude agents: security, maintainability, test quality and performance. Each agent runs its own analysis tool. A rule-based Evidence Verifier checks every finding against the real diff. An Aggregator merges the results into one draft review, and the draft is posted to GitHub (as a pending review) only after a developer approves it. PRism never merges or pushes code.

CMPSC 320 final project. The design documents are `PRism_Requirements_Document.pdf` and `PRism_Architecture_Design.pdf`. The build log, design changes, test results and benchmark results are in [`IMPLEMENTATION_NOTES.md`](IMPLEMENTATION_NOTES.md).

```
console (Streamlit :8501) ──HTTP──▶ FastAPI (:8000) ──▶ services ──▶ LangGraph workflow
                                                                      fetch → split → chunk
                                                                      → Security | Maintainability | Test | Performance (parallel)
                                                                      → Evidence Verifier (→ one revise) → Aggregator → draft
```

## Setup

Requires Python 3.12 (`uv` installs it if missing).

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
cp .env.example .env      # then fill in ANTHROPIC_API_KEY and GITHUB_TOKEN
mkdir -p data results
```

`.env` settings:

| Variable | Meaning |
|---|---|
| `ANTHROPIC_API_KEY` | Claude API key (never logged; redacted from traces and SQLite) |
| `CLAUDE_MODEL` | `claude-sonnet-5-5` for every agent, the summary and the baseline |
| `CLAUDE_TEMPERATURE` | `0` requested. The current API rejects `temperature` for this model, so PRism drops it and logs that. |
| `CLAUDE_EFFORT` | optional, default `medium` |
| `RUN_TOKEN_BUDGET` | maximum tokens per review run (chunks beyond it are listed as "not reviewed") |
| `CHUNK_TOKEN_LIMIT` | optional, default 12000 tokens per agent prompt chunk |
| `MAX_BENCH_USD` | the benchmark aborts if spend passes this |
| `GITHUB_TOKEN` | fine-grained token for the reviewed repo only: Pull requests read/write, Contents read-only, Commit statuses read-only (cannot merge) |
| `GITHUB_OWNER`, `GITHUB_REPO` | the repository PRism reviews (`shiwi2811/prism-testbed`) |

## Run

```bash
# API (port 8000) and review console (port 8501), in two terminals
.venv/bin/uvicorn prism.interface.api:app --port 8000
.venv/bin/streamlit run prism/interface/console.py --server.port 8501
```

Open http://localhost:8501, enter a PR number, click **Start review**, follow the run on the **Runs** page, then open the draft to edit, approve or reject it. The same actions are available over the API:

```bash
curl -X POST localhost:8000/reviews -H 'content-type: application/json' -d '{"pr_number": 1}'
curl localhost:8000/runs/<run_id>
curl localhost:8000/drafts/<draft_id>
curl -X POST localhost:8000/drafts/<draft_id>/approve -H 'content-type: application/json' -d '{"edits": [{"comment_index": 0, "action": "reword", "new_body": "..."}]}'
curl -X POST localhost:8000/drafts/<draft_id>/reject -H 'content-type: application/json' -d '{"reason": "..."}'
curl "localhost:8000/runs/<run_id>/trace?format=jsonl" -o trace.jsonl
```

## Tests (offline, no cost)

```bash
.venv/bin/python -m pytest -v
```

The suite uses a fake Claude client (recorded JSON answers in `tests/fixtures/claude_responses.json`) and a fake GitHub client (PR #1's real diff in `tests/fixtures/pr1.json`). The real analysis tools still run on that fixture.

## Benchmark

```bash
.venv/bin/python -m prism.evaluation.cli verify-key          # answer key hash check
.venv/bin/python -m prism.evaluation.cli cost-check --pr 1   # both configs on one PR + projection
.venv/bin/python -m prism.evaluation.cli run --runs 1        # 20 PRs x (team, baseline); posting is always off
```

Outputs: `results/benchmark_report.md`, `results/benchmark_results.json`, `results/benchmark_per_pr.csv` (plus `results/benchmark_raw_results.json` with every finding). The benchmark refuses to run if `benchmark/answer_key.json` no longer matches `benchmark/answer_key.sha256`.

The test bed (a small Flask app with 20 seeded PRs) is https://github.com/shiwi2811/prism-testbed. `benchmark/build_testbed.py` recreates its PRs and the answer key.

## Layout

```
prism/
  interface/      FastAPI controllers (api.py) and Streamlit console (console.py)
  services/       ReviewService, ApprovalService, TraceService
  orchestration/  Orchestrator (route, chunk, validate) and the LangGraph ReviewWorkflow
  agents/         Security, Maintainability, Test, Performance agents; Aggregator
  verification/   Finding schema, EvidenceVerifier
  tools/          Bandit, Ruff, Radon, pytest+coverage, performance heuristics
  integrations/   GitHubClient (read PRs, post pending reviews), ClaudeClient
  persistence/    SQLite RunRepository, JSONL TraceLogger, secret redaction
  evaluation/     answer key, baseline, scorer, harness, CLI
  domain.py       shared Pydantic models
benchmark/        frozen answer key + hash, test bed builder
tests/            offline pytest suite with fakes
results/          benchmark and test outputs
```
