# Results
Every number in README.md comes from a row below. Raw output of each run is in results/<run-id>/.

| ID | Metric | Value | Unit | Command | Date (UTC) | Environment | Commit | Raw |
|----|--------|-------|------|---------|------------|-------------|--------|-----|

## Environments
E1: Linux x86_64, 6 vCPU, 11 GB RAM, Python 3.12, no network, fake provider only (no claude CLI call), deps from requirements.lock

## Live-call budget
Cap for this repo: 12 calls (5 full runs x 2 calls + 2 spare). Used: 0 (run ids: none; live numbers: part 2, not run yet). Provider: `claude -p --model claude-sonnet-5-5 --output-format json`, subscription.
Calls that failed or were retried count toward the cap.
