from __future__ import annotations

import pytest
from conftest import load_captured

from feedback_crm.providers import ReplayMiss, ReplayProvider, append_row, recording_key


def test_a_hit_returns_the_recorded_answer(tmp_path):
    rows = tmp_path / "envelopes.jsonl"
    env = load_captured("claude-cli-success.synthetic.json")
    append_row(
        rows, {"run": 1, "prompt_hash": recording_key("claude-sonnet-5-5", "ping"), "envelope": env}
    )
    done = ReplayProvider(rows, "claude-sonnet-5-5").complete("ping")
    assert done.text == '{"ok": true}' and done.reported_model == "claude-sonnet-5-5"


def test_a_miss_fails_loudly(tmp_path):
    with pytest.raises(ReplayMiss):
        ReplayProvider(tmp_path / "none.jsonl", "claude-sonnet-5-5").complete("never recorded")


def test_the_key_depends_on_model_and_prompt_and_a_run_can_be_chosen(tmp_path):
    assert recording_key("m", "p") != recording_key("m2", "p") != recording_key("m", "p2")
    rows = tmp_path / "envelopes.jsonl"
    env = load_captured("claude-cli-success.synthetic.json")
    for run, text in ((1, "one"), (2, "two")):
        append_row(
            rows,
            {
                "run": run,
                "prompt_hash": recording_key("m", "p"),
                "envelope": dict(env, result=text),
            },
        )
    assert ReplayProvider(rows, "m").complete("p").text == "one"
    assert ReplayProvider(rows, "m", run=2).complete("p").text == "two"
