# Results
Every number in README.md comes from a row below. Raw output of each run is in results/<run-id>/.

| ID | Metric | Value | Unit | Command | Date (UTC) | Environment | Commit | Raw |
|----|--------|-------|------|---------|------------|-------------|--------|-----|
| R1 | tests passed (fresh clone, no network, fake provider only) | 210 | tests | `pytest -p no:cacheprovider` | 2026-12-17 | E1 | 53b683a | results/20261217-tests/pytest.txt |
| R2 | demo: reviews routed, each to exactly one team | 15 | reviews | `python -m feedback_crm demo` | 2026-12-17 | E1 | 53b683a | results/20261217-demo/routing.tsv |
| R3 | demo: Asana tasks written (12 for reviews + 4 for recurring problems) | 16 | tasks | `python -m feedback_crm demo` | 2026-12-17 | E1 | 53b683a | results/20261217-demo/run-log.txt |
| R4 | demo: recurring problems found | 4 | groups | `python -m feedback_crm demo` | 2026-12-17 | E1 | 53b683a | results/20261217-demo/routing.tsv |

The demo rows come from the scripted fake provider (data/fake-analysis.json), not from a model. The same run's report.html was byte-equal to docs/example-report.html (a test pins that file).

## Environments
E1: Linux x86_64, 6 vCPU, 11 GB RAM, Python 3.12, no network, fake provider only (no claude CLI call), deps from requirements.lock

## Live-call budget
Cap for this repo: 12 calls (5 full runs x 2 calls + 2 spare). Used: 0 (run ids: none; live numbers: part 2, not run yet). Provider: `claude -p --model claude-sonnet-5-5 --output-format json`, subscription.
Calls that failed or were retried count toward the cap.
