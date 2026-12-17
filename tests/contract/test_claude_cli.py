"""claude-cli provider against an injected runner that returns CLI-shaped JSON."""

from __future__ import annotations

import json
import subprocess

import pytest
from conftest import BAD, CAPTURED, load_captured

from feedback_crm.providers import (
    BudgetExceeded,
    CallBudget,
    ClaudeCliProvider,
    FakeProvider,
    ProviderDown,
    ProviderError,
)
from feedback_crm.providers.base import completion
from feedback_crm.providers.claude_cli import OTHER_AUTH
from feedback_crm.providers.fake import ENVELOPE


class Runner:
    """Stands in for subprocess.run; returns scripted stdout strings (or raises a timeout)."""

    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.calls = []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        out = self.outputs.pop(0)
        if out is TimeoutError:
            raise subprocess.TimeoutExpired(argv, kw["timeout"])
        return subprocess.CompletedProcess(argv, 0, out, "")


def provider(tmp_path, runner, cap=5):
    dirs = iter(str(tmp_path / f"cwd{i}") for i in range(10))
    return ClaudeCliProvider(
        CallBudget(tmp_path / "calls.jsonl", cap), runner=runner, workdir_factory=lambda: next(dirs)
    )


def text(name):
    return (CAPTURED / name).read_text()


SUCCESS = "claude-cli-success.synthetic.json"


def test_argv_disables_tools_mcp_settings_and_persistence(tmp_path):
    argv = provider(tmp_path, Runner()).argv()
    assert argv[:2] == ["claude", "-p"]
    assert argv[argv.index("--model") + 1] == "claude-sonnet-5-5"
    assert argv[argv.index("--output-format") + 1] == "json"
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--mcp-config") + 1] == '{"mcpServers":{}}'
    for flag in (
        "--strict-mcp-config",
        "--restricted",
        "--safe-mode",
        "--disable-slash-commands",
        "--no-session-persistence",
    ):
        assert flag in argv
    assert not [a for a in argv if "dangerously" in a or "bypass" in a or a == "--bare"]


def test_prompt_on_stdin_in_a_fresh_cwd_without_the_api_key(tmp_path, monkeypatch):
    for name in OTHER_AUTH:
        monkeypatch.setenv(name, "not-a-real-value")
    runner = Runner(text(SUCCESS))
    done = provider(tmp_path, runner).complete("secret prompt")
    argv, kw = runner.calls[0]
    assert kw["input"] == "secret prompt" and "secret prompt" not in argv
    assert kw["cwd"] == str(tmp_path / "cwd0")
    assert not [k for k in OTHER_AUTH if k in kw["env"]]
    assert done.text == '{"ok": true}'
    assert done.cost_usd == pytest.approx(0.0123)
    assert done.reported_model == "claude-sonnet-5-5"


def test_the_captured_auth_error_is_a_stop_despite_subtype_success(tmp_path):
    raw = load_captured("claude-cli-error-auth.json")
    assert raw["subtype"] == "success" and raw["is_error"] is True
    runner = Runner(text("claude-cli-error-auth.json"), text(SUCCESS))
    with pytest.raises(ProviderDown):
        provider(tmp_path, runner).complete("hi")
    assert len(runner.calls) == 1  # no retry on an error envelope


def test_bad_sample_truncated_json_is_retried_then_fails(tmp_path):
    bad = (BAD / "claude_cli_truncated.json").read_text()
    with pytest.raises(json.JSONDecodeError):
        json.loads(bad)
    p = provider(tmp_path, Runner(bad, bad))
    with pytest.raises(ProviderError):
        p.complete("hi")
    assert p.budget.used() == 2


def test_one_retry_after_invalid_json_counts_toward_the_cap(tmp_path):
    p = provider(tmp_path, Runner("", text(SUCCESS)))
    assert p.complete("hi", "analysis").text == '{"ok": true}'
    kinds = [json.loads(x)["kind"] for x in (tmp_path / "calls.jsonl").read_text().splitlines()]
    assert kinds == ["analysis", "analysis-retry"]


def test_a_timeout_is_retried_once(tmp_path):
    assert (
        provider(tmp_path, Runner(TimeoutError, text(SUCCESS))).complete("hi").text
        == '{"ok": true}'
    )


def test_the_cap_refuses_before_running(tmp_path):
    runner = Runner(text(SUCCESS))
    with pytest.raises(BudgetExceeded):
        provider(tmp_path, runner, cap=0).complete("hi")
    assert runner.calls == []


def test_the_retry_stops_at_the_cap(tmp_path):
    runner = Runner("not json", text(SUCCESS))
    with pytest.raises(BudgetExceeded):
        provider(tmp_path, runner, cap=1).complete("hi")
    assert len(runner.calls) == 1


def test_a_missing_binary_is_a_stop_and_counts(tmp_path):
    def runner(argv, **kw):
        raise FileNotFoundError(argv[0])

    p = ClaudeCliProvider(
        CallBudget(tmp_path / "c.jsonl", 3), runner=runner, workdir_factory=lambda: str(tmp_path)
    )
    with pytest.raises(ProviderDown, match="FileNotFoundError"):
        p.complete("hi")
    assert p.budget.used() == 1


def test_the_fake_envelope_follows_the_synthetic_fixture_key_by_key():
    def paths(value, prefix=""):
        if isinstance(value, dict):
            out = [(prefix, "dict")]
            for k, v in value.items():
                out += paths(v, f"{prefix}.{k}")
            return out
        if isinstance(value, list):
            return [(prefix, "list")] + [p for v in value for p in paths(v, f"{prefix}[]")]
        return [
            (
                prefix,
                type(value).__name__
                if not isinstance(value, int | float) or isinstance(value, bool)
                else "num",
            )
        ]

    fixture = load_captured(SUCCESS)
    fake = json.loads(json.dumps(ENVELOPE))
    fake["modelUsage"] = fixture["modelUsage"]  # filled per call by the fake
    fake["result"] = fixture["result"]
    assert paths(fake) == paths(fixture)


def test_the_fake_provider_is_deterministic_and_reads_the_model_from_model_usage():
    fake = FakeProvider(lambda p: p.upper(), model="m1")
    a, b = fake.complete("abc"), fake.complete("abc")
    assert a == b and a.text == "ABC"
    assert a.reported_model == "m1" and a.cost_usd == 0.0


def test_the_cost_of_a_call_is_the_total_and_each_model_is_kept():
    # reviewer case 4: a second model in modelUsage must not be left out of the call cost
    env = {
        "type": "result", "is_error": False, "result": "{}", "total_cost_usd": 0.012,
        "duration_ms": 10,
        "modelUsage": {
            "claude-sonnet-5-5": {"costUSD": 0.01}, "claude-haiku-5-5": {"costUSD": 0.002},
        },
    }  # fmt: skip
    done = completion(env, "claude-sonnet-5-5")
    assert done.cost_usd == 0.012
    assert done.model_costs_usd == {"claude-sonnet-5-5": 0.01, "claude-haiku-5-5": 0.002}
    assert done.reported_model == "claude-sonnet-5-5"
