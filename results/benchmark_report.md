# PRism benchmark report

- Date: 2026-11-29T20:12:23+00:00
- Model: claude-sonnet-5-5 (effort medium), temperature: 0.0 requested; rejected by the API, so not sent
- PRs: 20, runs per PR: 1, posting to GitHub: off
- Answer key: `benchmark/answer_key.json`, SHA-256 `65a1b1dfb6cc65d9b37576ede54245702a717a9167757f1c74cc5012be8e3910` (verified before the run)
- Match rule: same file and line within the defect's range +/- 3 lines.
- Precision = TP / (TP + FP); duplicates (extra findings on an already-found defect) are counted separately and excluded from both.
- Cost estimate: $2 per million input tokens, $10 per million output tokens (Sonnet 5.5).

## Summary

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
| Total tokens | 118678 | 33514 |
| Input tokens | 103788 | 24798 |
| Output tokens | 14890 | 8716 |
| Estimated cost (USD) | $0.36 | $0.14 |
| Escalated runs | 0 | 0 |

## Excluded PRs

- team: none
- baseline: none

## Per PR

| PR | Config | Findings | TP | FP | Dup | Missed/Defects | Time (s) | Cost |
|---|---|---|---|---|---|---|---|---|
| #1 | baseline | 2 | 1 | 1 | 0 | 1/2 | 2.45 | $0.006 |
| #1 | team | 3 | 2 | 0 | 1 | 0/2 | 6.72 | $0.018 |
| #2 | baseline | 3 | 1 | 2 | 0 | 0/1 | 2.63 | $0.007 |
| #2 | team | 2 | 1 | 1 | 0 | 0/1 | 5.65 | $0.017 |
| #3 | baseline | 3 | 1 | 1 | 1 | 0/1 | 2.96 | $0.007 |
| #3 | team | 2 | 1 | 0 | 1 | 0/1 | 5.7 | $0.018 |
| #4 | baseline | 2 | 1 | 1 | 0 | 0/1 | 2.85 | $0.006 |
| #4 | team | 4 | 1 | 2 | 1 | 0/1 | 7.71 | $0.020 |
| #5 | baseline | 4 | 1 | 1 | 2 | 0/1 | 4.45 | $0.009 |
| #5 | team | 6 | 1 | 3 | 2 | 0/1 | 9.16 | $0.029 |
| #6 | baseline | 2 | 1 | 1 | 0 | 0/1 | 2.82 | $0.005 |
| #6 | team | 2 | 1 | 0 | 1 | 0/1 | 4.66 | $0.014 |
| #7 | baseline | 6 | 1 | 4 | 1 | 0/1 | 5.82 | $0.012 |
| #7 | team | 7 | 1 | 2 | 4 | 0/1 | 9.1 | $0.033 |
| #8 | baseline | 4 | 1 | 1 | 2 | 0/1 | 3.92 | $0.010 |
| #8 | team | 6 | 1 | 0 | 5 | 0/1 | 7.28 | $0.030 |
| #9 | baseline | 4 | 2 | 1 | 1 | 0/2 | 3.24 | $0.007 |
| #9 | team | 2 | 2 | 0 | 0 | 0/2 | 5.6 | $0.017 |
| #10 | baseline | 6 | 1 | 1 | 4 | 0/1 | 5.8 | $0.011 |
| #10 | team | 2 | 1 | 0 | 1 | 0/1 | 6.11 | $0.016 |
| #11 | baseline | 0 | 0 | 0 | 0 | 1/1 | 1.42 | $0.002 |
| #11 | team | 2 | 1 | 0 | 1 | 0/1 | 6.75 | $0.015 |
| #12 | baseline | 1 | 1 | 0 | 0 | 0/1 | 2.04 | $0.003 |
| #12 | team | 1 | 1 | 0 | 0 | 0/1 | 5.37 | $0.010 |
| #13 | baseline | 4 | 1 | 3 | 0 | 0/1 | 4.66 | $0.009 |
| #13 | team | 2 | 1 | 1 | 0 | 0/1 | 6.56 | $0.015 |
| #14 | baseline | 1 | 1 | 0 | 0 | 0/1 | 1.82 | $0.003 |
| #14 | team | 1 | 1 | 0 | 0 | 0/1 | 5.28 | $0.011 |
| #15 | baseline | 2 | 2 | 0 | 0 | 0/2 | 2.13 | $0.005 |
| #15 | team | 2 | 2 | 0 | 0 | 0/2 | 6.65 | $0.013 |
| #16 | baseline | 1 | 1 | 0 | 0 | 0/1 | 1.27 | $0.004 |
| #16 | team | 2 | 1 | 1 | 0 | 0/1 | 5.5 | $0.014 |
| #17 | baseline | 5 | 1 | 3 | 1 | 0/1 | 7.79 | $0.018 |
| #17 | team | 2 | 1 | 0 | 1 | 0/1 | 6.64 | $0.022 |
| #18 | baseline | 1 | 1 | 0 | 0 | 0/1 | 1.55 | $0.004 |
| #18 | team | 1 | 1 | 0 | 0 | 0/1 | 4.92 | $0.013 |
| #19 | baseline | 2 | 1 | 1 | 0 | 0/1 | 2.66 | $0.005 |
| #19 | team | 2 | 1 | 1 | 0 | 0/1 | 6.29 | $0.016 |
| #20 | baseline | 3 | 2 | 1 | 0 | 0/2 | 3.19 | $0.007 |
| #20 | team | 2 | 2 | 0 | 0 | 0/2 | 5.56 | $0.015 |
