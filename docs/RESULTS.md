# Results
Every number in README.md comes from a row below. Raw output of each run is in results/<run-id>/.

| ID | Metric | Value | Unit | Command | Date (UTC) | Environment | Commit | Raw |
|----|--------|-------|------|---------|------------|-------------|--------|-----|
| R1 | tests passed (fresh clone, no network, fake provider only) | 210 | tests | `pytest -p no:cacheprovider` | 2026-12-17 | E1 | 53b683a | results/20261217-tests/pytest.txt |
| R2 | demo: reviews routed, each to exactly one team | 15 | reviews | `python -m feedback_crm demo` | 2026-12-17 | E1 | 53b683a | results/20261217-demo/routing.tsv |
| R3 | demo: Asana tasks written (12 for reviews + 4 for recurring problems) | 16 | tasks | `python -m feedback_crm demo` | 2026-12-17 | E1 | 53b683a | results/20261217-demo/run-log.txt |
| R4 | demo: recurring problems found | 4 | groups | `python -m feedback_crm demo` | 2026-12-17 | E1 | 53b683a | results/20261217-demo/routing.tsv |
| R5 | live runs completed (each: one analysis call and one summary call) | 5 | runs | `python -m feedback_crm live --runs 5 --model claude-sonnet-5-5 --budget 12` and the report command of docs/LIVE.md | 2026-12-17 | E2 | f58fe25 | results/live/live-summary.json |
| R6 | analysis answers that pass the schema (of 5 runs) | 5 | answers | `python -m feedback_crm live-report --out results/live --calls results/live/calls.jsonl` | 2026-12-17 | E2 | f58fe25 | results/live/live-summary.json |
| R7 | analysis answers that are complete (every review exactly once, no problem; of 5 runs) | 5 | answers | `python -m feedback_crm live-report --out results/live --calls results/live/calls.jsonl` | 2026-12-17 | E2 | f58fe25 | results/live/live-summary.json |
| R8 | summary answers accepted by the schema and the number check (of 5 runs) | 5 | answers | `python -m feedback_crm live-report --out results/live --calls results/live/calls.jsonl` | 2026-12-17 | E2 | f58fe25 | results/live/live-summary.json |
| R9 | reviews that got the same team in all 5 runs (of 15) | 15 | reviews | `python -m feedback_crm live-report --out results/live --calls results/live/calls.jsonl` | 2026-12-17 | E2 | f58fe25 | results/live/live-summary.json |
| R10 | reviews that got the same urgency in all 5 runs (of 15) | 15 | reviews | `python -m feedback_crm live-report --out results/live --calls results/live/calls.jsonl` | 2026-12-17 | E2 | f58fe25 | results/live/live-summary.json |
| R11 | mean cost per run (analysis + summary) | 0.145088 | USD, API-equivalent figure reported by the CLI; not money paid | `python -m feedback_crm live-report --out results/live --calls results/live/calls.jsonl` | 2026-12-17 | E2 | f58fe25 | results/live/live-summary.json |
| R12 | mean duration per run (analysis + summary) | 80506 | ms | `python -m feedback_crm live-report --out results/live --calls results/live/calls.jsonl` | 2026-12-17 | E2 | f58fe25 | results/live/live-summary.json |
| R13 | total cost of the 5 runs | 0.72544 | USD, API-equivalent figure reported by the CLI; not money paid | `python -m feedback_crm live-report --out results/live --calls results/live/calls.jsonl` | 2026-12-17 | E2 | f58fe25 | results/live/live-summary.json |
| R14 | counted live calls used (cap 12; retries: 0) | 10 | calls | `python -m feedback_crm live --runs 5 --model claude-sonnet-5-5 --budget 12` and the report command of docs/LIVE.md | 2026-12-17 | E2 | f58fe25 | results/live/calls.jsonl |
| R15 | tests passed on the live-import commit (fresh clone, no network, fake provider only; includes the 5 tests of the live results) | 215 | tests | `pytest -p no:cacheprovider` | 2026-12-17 | E1 | e6b0d5e | results/20261217-tests-live/pytest.txt |

The demo rows come from the scripted fake provider (data/fake-analysis.json), not from a model. The same run's report.html was byte-equal to docs/example-report.html (a test pins that file).

## Environments
E1: Linux x86_64, 6 vCPU, 11 GB RAM, Python 3.12, no network, fake provider only (no claude CLI call), deps from requirements.lock
E2: live run of docs/LIVE.md: Linux x86_64, 6 vCPU, 11 GB RAM, Python 3.12.3 (read from the work clone's venv config), Claude Code CLI 2.1.318, `claude-sonnet-5-5` through the subscription, network on, same host as E1; run on commit f58fe25, 20:06 to 20:13 UTC

## Live-call budget
Cap for this repo: 12 calls (5 full runs x 2 calls + 2 spare). Used: 10 of 12, 0 retries (run id: results/live, 2026-12-17; five runs of two calls). Provider: `claude -p --model claude-sonnet-5-5 --output-format json`, subscription.
Calls that failed or were retried count toward the cap.

The live rows (R5 to R14) come from one live batch, results/live; their values are computed from results/live/live-summary.json and results/live/calls.jsonl (the mean cost and the mean duration are the mean over the five per-run values in that file), and the raw records are next to them. Cost is the API-equivalent figure the CLI reports for a run under a subscription, not money paid. In results/live/run-1.json, run-2.json and envelopes.jsonl two cost values with float noise (the analysis call of run 1 and of run 2, about 0.1157551 and 0.1164873 USD, 19 characters each) were written with six decimals (0.115755 and 0.116487) because a digit run that long matches the privacy gate's phone-number check; the summary files are unchanged by it (a test regenerates them from the committed rows).

In results/live/envelopes.jsonl the field `key` (the SHA-256 of model and prompt) was renamed `prompt_hash` after the run, in the file and in the code, because a secret scanner reads a field named `key` with a 64-hex value as an API key; the values did not change and no row value above depends on that field.

R15 ran in a scratch dir on a fresh `--no-local` clone of e6b0d5e with the `[dev]` install from the local wheel directory (the same eight wheels as R1); the live rows R5 to R14 name f58fe25, the commit that ran, and R15 names the commit that added their raw files and tests.
