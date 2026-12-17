# Live measurement (part 2): plan, not run yet

Five full runs of the sample data on `claude-sonnet-5-5` through the Claude Code CLI. A full run is
two counted calls: the batch analysis and the management summary. Five runs are ten calls; the hard
cap in the code is twelve (two spare for retries). The run day is fixed to the demo day, so every
run sees the same prompts and the runs can be compared.

## Commands (from a fresh clone, one process at a time on the counter file)

As written here they keep the results inside the clone; the part two script passes one fixed
folder outside the clone as `--out` and `--calls` instead (Rules, below).

```bash
pip install -e .
python -m feedback_crm live --runs 5 --model claude-sonnet-5-5 --out results/live --calls results/live/calls.jsonl --budget 12
python -m feedback_crm live-report --out results/live --calls results/live/calls.jsonl
grep -rEl '[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}' results/live; echo "grep exit $? (1 = no address)"
```

A test runs the two `python -m feedback_crm` lines as written against a fake `claude` script on
PATH: ten counted calls, five complete runs, a sixth run takes calls eleven and twelve, and nothing
more is possible.

## Rules

- `--budget` defaults to zero, so a command without it makes no call. The cap counts every
  attempt, retries included, under a file lock; never change `--calls`, a new counter file means
  a new cap.
- A run whose record `results/live/run-<n>.json` exists is skipped: a stopped batch resumes
  without new calls for the runs already done.
- An error envelope (`is_error: true`), a missing `claude` binary or the cap stops the batch with
  exit code one; a timeout or unreadable JSON gets one retry first. The records written so far stay.
- Every record is scrubbed when it is written: `session_id` and `uuid` become fixed placeholders
  and every e-mail address becomes `<email>` (the CLI can pass the login address to the model;
  this happened in an earlier repo of this portfolio). The `grep` line above must find nothing.
- Subscription login only: `live` (and `demo --provider claude-cli`) exits with code two when
  `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL`, `CLAUDE_CODE_USE_BEDROCK` or
  `CLAUDE_CODE_USE_VERTEX` is set, and the provider removes the same names from the child
  environment.
- The part two script runs the commands above in a fresh clone of the reviewed commit (it exits
  when the clone's head is not that commit) and keeps `--out` and `--calls` at one fixed folder
  outside the clone, so a second start cannot open a new counter. It holds a lock there for the
  whole run (a second start exits) and refuses to start when the counter file exists, unless it
  is told to resume; a resume uses the same folder and counter.

## What is reported (`results/live/live-summary.json` and `.md`)

- Schema-valid rate over the runs: analysis answers that pass the JSON schema, analysis answers
  that are complete (every review exactly once, no problem), summary answers accepted by the schema
  and the number check.
- Cost and duration per run: the sum over the two calls of that run; each call record also
  keeps the cost of every model the call used.
- Routing agreement between runs: reviews that got the same team (and the same urgency) in all
  five runs, the mean agreement over run pairs, and the reviews that differ.
- Counted calls and retries from `calls.jsonl`.

## How cost is read

From each call's result envelope: the call cost is `total_cost_usd`, which covers every model the
CLI used for the call (it can use a second, smaller model next to the requested one). The cost of
each model, `modelUsage[<model>].costUSD`, is stored next to it as `model_costs_usd`; the reported
model is still read from the keys of `modelUsage`. It is the API-equivalent cost reported by the
Claude Code CLI; the runs are made
under a subscription, so it is not money paid. The CLI adds its own system prompt, so a call costs
more than the same prompt sent to the bare API.

Live numbers: part 2, not run yet.
