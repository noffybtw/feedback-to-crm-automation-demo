# Decisions

Longer notes behind the README decision table, and the exceptions from the shared repo conventions.

## Origin
The pipeline was first built as a two-hour case exercise, then cleaned up for this repo: every module
was rewritten in English, the retailer, its stores, people, products, order numbers and addresses were
invented, the reviews were rewritten (they stay Czech and Slovak, because the point of the demo is
feedback from a Czech-speaking market), and the test suite was ported test by test with English names.
Recorded model answers and screenshots of the exercise were not carried over.

## No runtime dependency
The schema check, the e-mail drafts (`email`), the HTML page (`html` + a template), the call counter
(`fcntl` lock) and the CLI (`argparse`) use the standard library. `jsonschema` was not added: the
answers use a small subset of JSON Schema, and the check is part of what the repo shows.

## The CLI's own schema flag is not used
The prompt carries the schema as text and the code checks the answer. The live provider uses only the
flag set confirmed for this portfolio (tools, MCP, settings, slash commands and session file off);
no structured-output flag was confirmed, so the answer is read from the envelope's `result` text.

## Due dates
The rule's SLA date (working days after the run day, weekends and listed holidays skipped) is the
due date. The model may propose an earlier `due_date` when the customer names a deadline; it is used
only when it is not before the run day and not after the SLA date. A date in the past, a date after
the SLA date and a malformed date are replaced by the SLA date and flagged on the case, the task and
the report.

## Prompt injection
The review texts go into the prompt as JSON data after a line that says they are data. That does not
stop a model from obeying them, and the rules map the model's category and urgency to the owner
and the SLA, so a steered classification still moves both. The guards limit it: a review rated two
stars or lower always gets a task with an SLA date, churn or legal risk always means urgency high,
an answer with keys the schema does not know is rejected for that review (rule-based fallback,
flagged), and a review whose text matches an instruction-like phrase (`injection_phrases` and
`injection_json_keys` in config/routing.json, English and Czech, matched without diacritics and
with a few words allowed between the words of a phrase) is flagged `possible_injection` and always
gets a task, whatever the model says; its owner still comes from the rules. The list catches the
obvious wording, not every injection.

## Fallback order
Per review: a valid item of this answer (an id the answer gives twice counts as a problem for that
review, whether the copies are valid or not, so neither is used), else a valid cached item of the same review text (the cache
is written only by `--record` from an answer without any problem), else the rule-based analysis
(Unsorted, urgency medium, a person sorts it). The origin of every analysis is on the case.

## Routing agreement between runs
The live report counts the reviews that got the same team (and the same urgency) in every run, and the mean
agreement over pairs of runs. That measures how repeatable the model's classification is on this data: if five
runs of the same prompt route a review to the same team, the answer does not depend on sampling noise. It does
not measure accuracy: a model can give the same wrong category every time, and no human labeled the reviews,
so there is nothing to count agreement with. A low agreement would show instability; a full agreement, as in the
one batch here, shows only stability on 15 reviews, one model and five runs. Accuracy needs labels from a person
and is the next step, not done.

## Nothing is removed from the out folder
A second run into the same folder overwrites its own files and reports the files an earlier run wrote
that this run did not; it never removes them (no delete steps anywhere in the repo).

## Extra modules
`cli.py` (subcommands demo, live, live-report) and `live.py` (the part 2 batch and its report) are
not in the plan's module list; the five pipeline modules and `providers/` are as planned.
