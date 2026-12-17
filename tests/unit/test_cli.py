from __future__ import annotations

import pytest
from conftest import run_cli

from feedback_crm import cli
from feedback_crm.providers.claude_cli import OTHER_AUTH


def test_live_report_on_an_empty_folder_reports_zero_runs(tmp_path):
    code, out = run_cli(
        ["live-report", "--out", str(tmp_path / "none"), "--calls", str(tmp_path / "c.jsonl")]
    )
    assert code == 0
    assert "- Runs: 0" in out and "Counted calls: 0" in out


def test_record_needs_a_cache(capsys):
    with pytest.raises(SystemExit) as caught:
        cli.main(["demo", "--record"])
    assert caught.value.code == 2


def test_replay_without_recordings_is_one_error_line(tmp_path):
    code, out = run_cli(["demo", "--provider", "replay", "--out", str(tmp_path / "o")])
    assert code == 2
    assert out == "ERROR: --provider replay needs --recordings <envelopes.jsonl>\n"


def test_a_budget_above_the_hard_cap_is_refused(capsys):
    with pytest.raises(SystemExit):
        cli.main(["live", "--budget", "13"])
    assert "between 0 and 12" in capsys.readouterr().err


@pytest.mark.parametrize("name", OTHER_AUTH)
def test_live_refuses_to_start_with_another_auth_variable_set(tmp_path, monkeypatch, name):
    for other in OTHER_AUTH:
        monkeypatch.delenv(other, raising=False)
    monkeypatch.setenv(name, "")
    calls = tmp_path / "calls.jsonl"
    argv = ["--out", str(tmp_path / "o"), "--calls", str(calls), "--budget", "2"]
    for command in (["live", "--runs", "1"], ["demo", "--provider", "claude-cli"]):
        code, out = run_cli([*command, *argv])
        assert (code, out) == (2, f"ERROR: {name} set: refusing, subscription login only\n")
    assert not calls.exists() and not (tmp_path / "o").exists()
