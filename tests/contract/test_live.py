"""Part 2 plan, offline: five full runs = ten counted calls under the cap of twelve, resume, stop
rules, the report numbers, and the docs/LIVE.md commands run as written against a fake `claude`."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys

from conftest import CAPTURED, DAY, ROOT

from feedback_crm import demo, live, routing
from feedback_crm.providers import CallBudget, ClaudeCliProvider
from feedback_crm.providers.fake import envelope, scripted

FAKE_CLAUDE = """#!{python}
import json, sys
sys.path.insert(0, {src!r})
from feedback_crm.providers.fake import envelope, scripted
prompt = sys.stdin.read()
args = sys.argv[1:]
model = args[args.index("--model") + 1]
text = scripted({answers!r})(prompt)
print(json.dumps(envelope(text, model, prompt)))
"""


def runner_from(respond, error_on=()):
    calls = []

    def runner(argv, **kw):
        calls.append(kw["input"])
        if len(calls) in error_on:
            return subprocess.CompletedProcess(
                argv, 1, (CAPTURED / "claude-cli-error-auth.json").read_text(), ""
            )
        model = argv[argv.index("--model") + 1]
        return subprocess.CompletedProcess(
            argv, 0, json.dumps(envelope(respond(kw["input"]), model)), ""
        )

    runner.calls = calls
    return runner


def provider(tmp_path, runner, cap=12):
    return ClaudeCliProvider(
        CallBudget(tmp_path / "calls.jsonl", cap),
        runner=runner,
        workdir_factory=lambda: str(tmp_path),
    )


def test_five_runs_are_ten_counted_calls_and_resume_makes_no_new_call(tmp_path):
    runner = runner_from(scripted(demo.FAKE_ANSWERS))
    p = provider(tmp_path, runner)
    code, message = live.run_batch(
        5, p, demo.DATA_FILE, routing.CONFIG_FILE, DAY, tmp_path / "live"
    )
    assert (code, message) == (0, "5 new run(s), 0 already recorded")
    assert p.budget.used() == 10
    kinds = [json.loads(x)["kind"] for x in (tmp_path / "calls.jsonl").read_text().splitlines()]
    assert kinds == ["analysis", "summary"] * 5
    code, message = live.run_batch(
        5, p, demo.DATA_FILE, routing.CONFIG_FILE, DAY, tmp_path / "live"
    )
    assert (code, message) == (0, "0 new run(s), 5 already recorded") and p.budget.used() == 10


def test_an_error_envelope_stops_the_batch_and_keeps_the_runs_done(tmp_path):
    runner = runner_from(scripted(demo.FAKE_ANSWERS), error_on=(5,))
    p = provider(tmp_path, runner)
    code, message = live.run_batch(
        5, p, demo.DATA_FILE, routing.CONFIG_FILE, DAY, tmp_path / "live"
    )
    assert code == 1 and message.startswith("stopped in run 3: ")
    assert sorted(x.name for x in (tmp_path / "live").glob("run-*.json")) == [
        "run-1.json",
        "run-2.json",
    ]
    assert p.budget.used() == 5  # no retry on an error envelope


def test_the_cap_stops_a_sixth_run_halfway(tmp_path):
    p = provider(tmp_path, runner_from(scripted(demo.FAKE_ANSWERS)), cap=11)
    code, message = live.run_batch(
        6, p, demo.DATA_FILE, routing.CONFIG_FILE, DAY, tmp_path / "live"
    )
    assert code == 1 and "live-call cap 11 reached" in message
    assert p.budget.used() == 11


def test_the_report_counts_valid_answers_cost_and_routing_agreement(tmp_path):
    good = scripted(demo.FAKE_ANSWERS)
    count = {"n": 0}

    def respond(prompt):
        count["n"] += 1
        text = good(prompt)
        if count["n"] == 3:  # run 2 analysis: R04 goes to another category, so another team
            data = json.loads(text)
            data["analyses"][3]["category"] = "Delivery"
            text = json.dumps(data, ensure_ascii=False)
        if count["n"] == 6:  # run 3 summary: a number that is not in the input
            text = json.dumps(
                {"findings": ["999 reviews.", "a", "b"], "recommendations": ["c", "d"]}
            )
        return text

    p = provider(tmp_path, runner_from(respond))
    assert live.run_batch(3, p, demo.DATA_FILE, routing.CONFIG_FILE, DAY, tmp_path / "live")[0] == 0
    s = live.write_summary(tmp_path / "live", tmp_path / "calls.jsonl")
    assert (s["runs"], s["analysis_schema_valid"], s["analysis_complete"], s["summary_valid"]) == (
        3,
        3,
        3,
        2,
    )
    assert s["counted_calls"] == 6 and s["retries"] == 0
    assert s["per_run"][0] == {"run": 1, "cost_usd": 0.0, "duration_ms": 0}
    assert s["team_agreement"]["same_in_all_runs"] == 14
    assert s["team_agreement"]["differ"] == {
        "R04": ["Store Riverside", "Logistics", "Store Riverside"]
    }
    assert s["requested_models"] == ["claude-sonnet-5-5"]
    md = (tmp_path / "live" / "live-summary.md").read_text(encoding="utf-8")
    assert "Summary answers accepted (schema and number check): 2/3" in md


def test_agreement_counts_reviews_that_differ_between_runs():
    records = [
        {"routes": [{"id": "R01", "team": "A"}, {"id": "R02", "team": "B"}]},
        {"routes": [{"id": "R01", "team": "A"}, {"id": "R02", "team": "C"}]},
        {"routes": [{"id": "R01", "team": "A"}, {"id": "R02", "team": "B"}]},
    ]
    a = live.agreement(records, "team")
    assert (a["same_in_all_runs"], a["reviews"]) == (1, 2)
    assert a["pairwise_mean"] == round((1.0 + 0.5 + 0.5) / 3, 4)
    assert a["differ"] == {"R02": ["B", "C", "B"]}


def live_md_commands():
    text = (ROOT / "docs" / "LIVE.md").read_text(encoding="utf-8")
    block = re.search(r"```bash\n(.*?)```", text, re.S).group(1)
    return [line for line in block.splitlines() if line.startswith("python -m feedback_crm")]


def test_the_live_md_commands_run_as_written_against_a_fake_claude(tmp_path):
    commands = live_md_commands()
    assert len(commands) == 2 and "--budget 12" in commands[0] and "--runs 5" in commands[0]
    assert "--model claude-sonnet-5-5" in commands[0]
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "claude"
    fake.write_text(
        FAKE_CLAUDE.format(
            python=sys.executable, src=str(ROOT / "src"), answers=str(demo.FAKE_ANSWERS)
        )
    )
    fake.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
    for command in commands:
        argv = shlex.split(command)
        argv[0] = sys.executable
        proc = subprocess.run(
            argv, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=300
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
    calls = (tmp_path / "results" / "live" / "calls.jsonl").read_text().splitlines()
    assert len(calls) == 10
    s = json.loads((tmp_path / "results" / "live" / "live-summary.json").read_text())
    assert (s["runs"], s["analysis_complete"], s["summary_valid"]) == (5, 5, 5)
    # a sixth run would need calls 11 and 12, and a seventh is refused by the cap
    argv = shlex.split(commands[0].replace("--runs 5", "--runs 6"))
    argv[0] = sys.executable
    assert (
        subprocess.run(argv, cwd=tmp_path, env=env, capture_output=True, timeout=300).returncode
        == 0
    )
    assert len((tmp_path / "results" / "live" / "calls.jsonl").read_text().splitlines()) == 12
