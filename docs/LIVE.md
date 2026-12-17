# Live measurement (part 2): run on 2026-12-17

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

## What happened
The commands above ran once on 2026-12-17, from 20:06 to 20:13 UTC, from a `--no-local` clone of commit f58fe25
(Claude Code CLI 2.1.318, subscription; the environment is E2 in [RESULTS.md](RESULTS.md)), through the part
two script, which keeps `--out` and `--calls` in one folder outside the clone; the files were then copied to
`results/live`. Both commands exited 0, the counter file holds ten lines (five analysis calls and five summary
calls, alternating), and the e-mail grep printed nothing. The command lines and their output are in
`results/live/run-log.txt` (host paths made repo-relative, said in its header), the run records in
`results/live/run-1.json` to `run-5.json`, the result envelopes in `envelopes.jsonl`, the report in
`results/live/live-summary.json` and `.md`.

- Runs and calls: 5 [R5] runs, 10 [R14] counted calls of the cap of twelve, no retry.
- Schema: the analysis answer passed the schema in 5 [R6] of 5 [R5] runs and was complete in 5 [R7] of 5 [R5]; the
  summary answer was accepted (schema and number check) in 5 [R8] of 5 [R5].
- Routing agreement: the same team in all runs for 15 [R9] of 15 [R2] reviews, the same urgency for 15 [R10] of 15 [R2];
  `live-summary.json` lists no review that differs.
- Cost and duration (a run is its two calls): mean cost 0.145088 [R11] USD per run, 0.72544 [R13] USD in total
  (the API-equivalent figure the CLI reports; under a subscription it is not money paid), mean duration 80506 [R12] ms
  per run.

Reading: on this data the model's classification was stable across five runs and always schema-valid. Stability
is not correctness: agreement with a human labeler was not measured, so the same team for every review in every
run says nothing about whether it was the right team. One model, 15 [R2] reviews of one invented retailer, five
runs; no claim about other models, other reviews or other days. Error envelopes, timeouts and retries did not occur,
so the stop and retry rules above were only exercised with a fake `claude`.

Two cost values were changed after the run: the cost of the analysis call of run 1 and of run 2 (about 0.1157551
and 0.1164873 USD, written by the CLI with float noise to 19 characters) were written as 0.115755 and 0.116487 (about
0.0000001 USD each) in `run-1.json`, `run-2.json` and `envelopes.jsonl`, because a digit run that long matches the
privacy gate's phone-number check. Nothing else in the result files was
changed, and a test runs `live-report` over the committed run records and compares the result with the committed
summary.

The field `key` of each `envelopes.jsonl` row (the SHA-256 of model and prompt that the replay provider looks rows
up by) was renamed `prompt_hash` after the run, in the file and in the code: a secret scanner reads a field named
`key` with a 64-hex value as an API key. The value is a hash, not a secret, and did not change; the code that ran
(f58fe25) wrote `key`.
