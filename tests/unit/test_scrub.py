"""Masking at write time: raw session ids, uuids and e-mail addresses never reach disk."""

from __future__ import annotations

import json
import subprocess

from conftest import DAY

from feedback_crm import demo, live, routing
from feedback_crm.providers import CallBudget, ClaudeCliProvider, scrub
from feedback_crm.providers.base import (
    EMAIL,
    EMAIL_PLACEHOLDER,
    SESSION_PLACEHOLDER,
    UUID_PLACEHOLDER,
)
from feedback_crm.providers.fake import envelope, scripted

RAW_SESSION = "f00dbabe-cafe-4bad-beef-feedfacecafe"
RAW_UUID = "deadbeef-cafe-4bad-beef-c0ffeec0ffee"
ADDRESS = "account.owner@mailhost.example.com"


def leaky_runner():
    """Answers like the scripted model, but the envelope carries raw ids and the account address
    (in the reply text, in a modelUsage key and in stderr), as a real CLI might."""
    respond = scripted(demo.FAKE_ANSWERS)

    def runner(argv, **kw):
        text = respond(kw["input"]).replace("care@brdovka.example", ADDRESS)
        env = envelope(text, "claude-sonnet-5-5", kw["input"])
        env.update(session_id=RAW_SESSION, uuid=RAW_UUID)
        env["modelUsage"][ADDRESS] = {"costUSD": 0.001}
        return subprocess.CompletedProcess(argv, 0, json.dumps(env), f"logged in as {ADDRESS}")

    return runner


def test_scrub_masks_at_any_depth_and_does_not_mutate_the_input():
    value = {
        "session_id": RAW_SESSION,
        "uuid": RAW_UUID,
        "a": [{"b": f"mail {ADDRESS}"}],
        ADDRESS: 1,
    }
    before = json.dumps(value)
    clean = scrub(value)
    assert json.dumps(value) == before
    assert clean == {
        "session_id": SESSION_PLACEHOLDER, "uuid": UUID_PLACEHOLDER,
        "a": [{"b": f"mail {EMAIL_PLACEHOLDER}"}],
        EMAIL_PLACEHOLDER: 1,
    }  # fmt: skip
    assert not EMAIL.search(EMAIL_PLACEHOLDER)


def test_raw_ids_and_addresses_of_a_live_batch_never_reach_disk(tmp_path):
    out = tmp_path / "live"
    p = ClaudeCliProvider(
        CallBudget(tmp_path / "calls.jsonl", 12),
        runner=leaky_runner(),
        workdir_factory=lambda: str(tmp_path),
    )
    code, _ = live.run_batch(2, p, demo.DATA_FILE, routing.CONFIG_FILE, DAY, out)
    assert code == 0
    live.write_summary(out, tmp_path / "calls.jsonl")
    written = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert {p.name for p in written} >= {
        "run-1.json",
        "run-2.json",
        "envelopes.jsonl",
        "live-summary.json",
        "calls.jsonl",
    }
    for path in written:
        data = path.read_text(encoding="utf-8")
        for raw in (RAW_SESSION, RAW_UUID, ADDRESS, "mailhost", "care@brdovka.example"):
            assert raw not in data, (path.name, raw)
        assert not EMAIL.search(data), path.name
    rows = [json.loads(x) for x in (out / "envelopes.jsonl").read_text().splitlines()]
    assert {r["envelope"]["session_id"] for r in rows} == {SESSION_PLACEHOLDER}
