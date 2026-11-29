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

_Filled in as problems happen._

## 3. Changes from the original design

_Filled in as changes are made._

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
