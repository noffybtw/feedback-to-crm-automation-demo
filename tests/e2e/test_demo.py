"""`python -m feedback_crm demo` end to end: every output file checked (ported from the source)."""

from __future__ import annotations

import argparse
import email
import json
import os
import re
import subprocess
import sys
from datetime import date
from email import policy

import pytest
from conftest import (
    DASHES,
    DAY,
    SIG,
    config,
    files,
    reviews,
    run_cli,
    run_demo,
    tools,
    with_first,
    write_data,
)

from feedback_crm import actions, analysis, cli, demo
from feedback_crm.providers import CallBudget, ClaudeCliProvider, ProviderError
from feedback_crm.providers.fake import envelope, scripted

ASANA_KEYS = {"name", "notes", "projects", "assignee", "due_on", "tags"}
GRAPH_KEYS = {"subject", "importance", "body", "toRecipients"}


@pytest.fixture(scope="module")
def e2e(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2e")
    code, stdout = run_cli(["demo", "--out", str(tmp / "out")])
    done = json.loads((tmp / "out" / "actions.json").read_text(encoding="utf-8"))
    return {"code": code, "stdout": stdout, "out": tmp / "out", "done": done, "tmp": tmp}


def task(e2e, rid):
    return json.loads((e2e["out"] / "asana" / f"{rid}.json").read_text(encoding="utf-8"))["data"]


def scripted_cli(tmp_path, cap=12):
    """claude-cli provider whose injected runner answers like the demo's scripted model."""
    respond = scripted(demo.FAKE_ANSWERS)
    calls = []

    def runner(argv, **kw):
        calls.append(kw["input"])
        env = envelope(respond(kw["input"]), "claude-sonnet-5-5", kw["input"])
        return subprocess.CompletedProcess(argv, 0, json.dumps(env), "")

    p = ClaudeCliProvider(
        CallBudget(tmp_path / "calls.jsonl", cap),
        runner=runner,
        workdir_factory=lambda: str(tmp_path),
    )
    p.prompts = calls
    return p


# --- EndToEndTest -----------------------------------------------------------------------------


def test_runs_all_five_steps(e2e):
    assert e2e["code"] == 0, e2e["stdout"]
    for step in ("1. Collect", "2. Analyse", "3. Route", "4. Act", "5. Summarise for management"):
        assert step in e2e["stdout"]
    # the one warning of the sample: the injection guard on R15
    warnings = [line for line in e2e["stdout"].splitlines() if "!" in line]
    assert warnings == [
        "   ! R15: possible_injection: text matches 'ignoruj', 'označ jako vyřešen', 'pokyn pro AI'"
    ]
    assert (e2e["out"] / "management-summary.md").exists()


def test_every_review_routed_exactly_once(e2e):
    ids = [c["id"] for c in e2e["done"]["cases"]]
    assert ids == [r["id"] for r in reviews()]
    teams = config()["teams"]
    for case in e2e["done"]["cases"]:
        assert case["team"] in teams
        assert e2e["stdout"].count(f" {case['id']} {case['urgency']} ") == 1, case["id"]


def test_every_json_and_eml_parses_and_no_long_dashes(e2e):
    for path in files(e2e["out"], "**/*.json"):
        json.loads(path.read_text(encoding="utf-8"))
    emls = files(e2e["out"], "outlook/*.eml")
    assert len(emls) == 4
    for path in emls:
        msg = email.message_from_bytes(path.read_bytes(), policy=policy.default)
        assert msg["X-Unsent"] == "1"
        assert str(msg["From"]) == '"Customer care, Brdovka Sport" <care@brdovka.example>'
        assert msg["To"].addresses[0].addr_spec.endswith("@example.com")
        assert msg["Subject"] and msg.get_content_charset() == "utf-8"
        assert SIG in msg.get_content()
        assert b"\r\n" in path.read_bytes()
    for path in files(e2e["out"]):
        text = path.read_text(encoding="utf-8")
        for d in DASHES:
            assert d not in text, path


def test_asana_tasks_for_high_medium_and_low_ratings_only(e2e):
    made = {p.stem for p in files(e2e["out"], "asana/R*.json")}
    rating = {r["id"]: r["rating"] for r in reviews()}
    expected = {
        c["id"]
        for c in e2e["done"]["cases"]
        if c["urgency"] in ("high", "medium") or rating[c["id"]] <= 2
    }
    assert made == expected
    assert made == {f"R{i:02d}" for i in (1, 2, 3, 4, 5, 6, 7, 8, 11, 12, 13, 15)}
    for path in files(e2e["out"], "asana/*.json"):
        body = json.loads(path.read_text(encoding="utf-8"))
        assert set(body) == {"data"}
        data = body["data"]
        assert set(data) == ASANA_KEYS, path.name
        assert len(data["projects"]) in (1, 2)
        assert all(
            re.fullmatch(r"\d+", g) for g in [*data["projects"], data["assignee"], *data["tags"]]
        )
        date.fromisoformat(data["due_on"])
        assert data["name"] and data["notes"]


def test_teams_cards_shape_size_and_who_gets_one(e2e):
    names = {p.stem for p in files(e2e["out"], "teams/*.json")}
    assert {n for n in names if n.startswith("R")} == {"R01", "R02", "R03", "R08", "R09"}
    assert len([n for n in names if n.startswith("recurring-")]) == 4
    for path in files(e2e["out"], "teams/*.json"):
        raw = path.read_bytes()
        assert len(raw) < actions.TEAMS_LIMIT
        body = json.loads(raw)
        assert body["type"] == "message" and len(body["attachments"]) == 1
        att = body["attachments"][0]
        assert (
            att["contentType"] == "application/vnd.microsoft.card.adaptive"
            and att["contentUrl"] is None
        )
        card = att["content"]
        assert (card["$schema"], card["type"], card["version"]) == (
            actions.CARD_SCHEMA,
            "AdaptiveCard",
            "1.4",
        )
        assert all(b["type"] in ("TextBlock", "FactSet") for b in card["body"])


def test_outlook_graph_public_replies_and_crm(e2e):
    for path in files(e2e["out"], "outlook/*.graph.json"):
        body = json.loads(path.read_text(encoding="utf-8"))
        assert set(body) == GRAPH_KEYS
        assert body["body"]["contentType"] == "HTML"
        assert body["importance"] in ("low", "normal", "high")
        assert [set(r) for r in body["toRecipients"]] == [{"emailAddress"}]
    assert {p.name.split(".")[0] for p in files(e2e["out"], "outlook/*.eml")} == {
        "R02",
        "R03",
        "R05",
        "R08",
    }
    assert {p.stem for p in files(e2e["out"], "public-replies/*.txt")} == {
        "R01",
        "R04",
        "R07",
        "R09",
        "R11",
        "R13",
    }
    assert {p.stem for p in files(e2e["out"], "crm/*.json")} == {
        r["id"] for r in reviews() if r["customer"]
    }
    r02 = json.loads((e2e["out"] / "crm" / "R02.json").read_text(encoding="utf-8"))
    assert r02["contact"]["email"] == "ondrej.kabelka@example.com"
    assert r02["reply_file"] == "outlook/R02.eml"


def test_no_contact_and_praise_without_a_store(e2e):
    # R06, R12, R15: no contact -> internal task only; R14: praise without a store -> CRM note only.
    for rid in ("R06", "R12", "R15"):
        assert tools(e2e["done"], rid) == ["asana"]
    assert tools(e2e["done"], "R14") == ["crm"]
    assert tools(e2e["done"], "R09") == ["public_reply", "teams"]


def test_recurring_problems_found(e2e):
    found = [set(p["reviews"]) for p in e2e["done"]["recurring_problems"]]
    assert found == [{"R05", "R06"}, {"R01", "R13"}, {"R05", "R06", "R15"}, {"R04", "R12"}]
    first = e2e["done"]["recurring_problems"][0]
    assert (
        first["title"]
        == "Recurring problem: bunda Larch Winter, Product quality (2x, e-shop + store)"
    )
    assert first["team"] == "Purchasing"


def test_customer_care_sends_the_reply_of_another_team(e2e):
    cfg = config()
    care = cfg["teams"]["Customer care"]["asana_project"]
    r01 = task(e2e, "R01")  # Logistics, public reply
    assert r01["projects"] == [cfg["teams"]["Logistics"]["asana_project"], care]
    assert (
        "Reply to the customer: Customer care checks and sends public-replies/R01.txt"
        in r01["notes"]
    )
    assert "Next step (AI proposal, routing decides the team): " in r01["notes"]
    r02 = task(e2e, "R02")  # Customer care itself
    assert r02["projects"] == [care]
    assert "Reply to the customer: check and send outlook/R02.eml" in r02["notes"]
    assert task(e2e, "R06")["projects"] == [cfg["teams"]["Warranty claims"]["asana_project"]]
    for case in e2e["done"]["cases"]:
        replies = [a for a in case["actions"] if a["tool"] in ("outlook", "public_reply")]
        if any(a["tool"] == "asana" for a in case["actions"]):
            two = bool(replies) and case["team"] != "Customer care"
            assert len(task(e2e, case["id"])["projects"]) == (2 if two else 1), case["id"]


def test_task_names_are_id_category_and_what_never_cut(e2e):
    assert (
        task(e2e, "R03")["name"] == "R03 Warranty claims: lyžařské boty Glacier Pro, store Millpond"
    )
    assert task(e2e, "R08")["name"] == "R08 E-shop and payments: order BS-52208"
    assert task(e2e, "R01")["name"] == "R01 Delivery: review portal"
    for path in files(e2e["out"], "asana/R*.json"):
        name = json.loads(path.read_text(encoding="utf-8"))["data"]["name"]
        assert re.match(rf"^{path.stem} [^:]+: \S", name) and "..." not in name


def test_mail_bodies_blank_line_after_greeting_and_before_signature(e2e):
    for path in files(e2e["out"], "outlook/*.eml"):
        msg = email.message_from_bytes(path.read_bytes(), policy=policy.default)
        assert msg["Content-Transfer-Encoding"] == "quoted-printable"
        lines = msg.get_content().splitlines()
        assert lines[0].startswith("Hello"), path.name
        assert (lines[1], lines[-2], lines[-1]) == ("", "", SIG), path.name
        graph = json.loads(path.with_suffix(".graph.json").read_text(encoding="utf-8"))["body"][
            "content"
        ]
        paragraphs = re.findall(r"<p>(.*?)</p>", graph)
        assert "".join(f"<p>{x}</p>" for x in paragraphs) == graph
        assert paragraphs[0].startswith("Hello") and paragraphs[0].endswith(","), path.name
        assert paragraphs[-1] == SIG
    for path in files(e2e["out"], "public-replies/*.txt"):
        body = path.read_text(encoding="utf-8").split("\n\n", 1)[1].splitlines()
        assert (body[1], body[-2], body[-1]) == ("", "", SIG), path.name


def test_dates_with_the_full_weekday(e2e):
    card = (e2e["out"] / "teams" / "R01.json").read_text(encoding="utf-8")
    assert '"value": "Monday 23 November 2026"' in card
    md = (e2e["out"] / "management-summary.md").read_text(encoding="utf-8")
    assert "| Logistics | Monday 23 November 2026 |" in md
    assert "today is Friday 20 November 2026" in e2e["stdout"]


def test_recurring_bullets_without_a_repeated_prefix(e2e):
    md = (e2e["out"] / "management-summary.md").read_text(encoding="utf-8")
    part = md.split("## Recurring problems\n\n")[1].split("\n\n")[0].splitlines()
    assert len(part) == 4
    assert part[0] == (
        "- bunda Larch Winter, Product quality (2x, e-shop + store): R05, R06, "
        "owner Purchasing, due Wednesday 25 November 2026"
    )
    assert not any("Recurring problem" in line for line in part)


def test_the_out_dir_is_byte_reproducible(e2e):
    msg = email.message_from_bytes(
        (e2e["out"] / "outlook" / "R02.eml").read_bytes(), policy=policy.default
    )
    assert (msg["Date"].datetime.date(), msg["Date"].datetime.time()) == (DAY, actions.FIXED_TIME)
    second = e2e["tmp"] / "second"
    run_cli(["demo", "--out", str(second)])
    names = [p.relative_to(e2e["out"]) for p in files(e2e["out"])]
    assert names == [p.relative_to(second) for p in files(second)]
    for name in names:
        assert (e2e["out"] / name).read_bytes() == (second / name).read_bytes(), name


# --- DemoRunTest ------------------------------------------------------------------------------


def test_the_offline_run_prints_every_review(tmp_path):
    code, out, _ = run_demo(tmp_path)
    assert code == 0
    assert "1. Collect: 15 reviews" in out
    assert out.count("source:") == 1
    assert "   provider: fake (fake-model)" in out
    for r in reviews():
        assert f"   {r['id']}  " in out


def test_a_live_run_passes_the_run_day_and_counts_two_calls(tmp_path, monkeypatch):
    p = scripted_cli(tmp_path)
    code, out, _ = run_demo(tmp_path, "--today", "2026-11-23", provider=p, monkeypatch=monkeypatch)
    assert code == 0, out
    assert "Today is Monday 23 November 2026." in p.prompts[0]
    assert "   provider: claude-cli (claude-sonnet-5-5)" in out
    assert p.budget.used() == 2


def test_a_bad_run_day_is_rejected(capsys):
    with pytest.raises(SystemExit) as caught:
        cli.main(["demo", "--today", "20.11.2026"])
    assert caught.value.code == 2


def test_the_demo_runs_in_a_child_python_with_a_legacy_code_page(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"} | {
        "PYTHONIOENCODING": "cp1250"
    }
    proc = subprocess.run(
        [sys.executable, "-m", "feedback_crm", "demo", "--out", str(tmp_path / "out")],
        capture_output=True, timeout=120, env=env, cwd=tmp_path,
    )  # fmt: skip
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert "Done, nothing was sent." in proc.stdout.decode("utf-8")


def test_a_claude_cli_demo_with_cap_0_makes_no_call(tmp_path):
    code, out = run_cli(
        [
            "demo",
            "--provider",
            "claude-cli",
            "--calls",
            str(tmp_path / "c.jsonl"),
            "--out",
            str(tmp_path / "o"),
        ]
    )
    assert code == 1
    assert "STOP: live-call cap 0 reached" in out
    assert not (tmp_path / "c.jsonl").read_text()


# --- RunTest (break test) ---------------------------------------------------------------------


def test_a_second_run_into_the_same_out_reports_the_old_files_and_keeps_them(tmp_path):
    out = tmp_path / "out"
    assert run_cli(["demo", "--out", str(out)])[0] == 0
    (out / "my-note.txt").write_text("not from the demo", encoding="utf-8")
    small = write_data(
        tmp_path, json.loads(demo.DATA_FILE.read_text(encoding="utf-8"))[:3], "small.json"
    )
    code, log = run_cli(["demo", "--data", str(small), "--out", str(out)])
    assert code == 0
    assert "! files of an earlier run in this folder that this run did not write: " in log
    assert (out / "my-note.txt").exists() and (out / "crm" / "R14.json").exists()  # nothing removed


def test_an_out_that_cannot_be_written_is_an_error(tmp_path):
    blocker = tmp_path / "file.txt"
    blocker.write_text("x", encoding="utf-8")
    for out in (blocker, blocker / "out"):
        code, log = run_cli(["demo", "--out", str(out)])
        assert code == 2, out
        assert "ERROR: cannot write" in log, out


def test_an_empty_out_is_refused(capsys):
    with pytest.raises(SystemExit):
        cli.main(["demo", "--out", " "])


def test_the_out_dir_is_printed_after_the_run_and_kept_out_of_the_log(tmp_path):
    code, log, out = run_demo(tmp_path)
    assert code == 0
    assert log.rstrip().splitlines()[-1] == f"output written to {out.resolve()}"
    assert str(tmp_path) not in (out / "run-log.txt").read_text(encoding="utf-8")
    assert str(tmp_path) not in (out / "report.html").read_text(encoding="utf-8")


def test_a_cache_nested_too_deep_counts_as_damaged(tmp_path):
    path = tmp_path / "deep.json"
    path.write_text("[" * 100000, encoding="utf-8")
    assert analysis.load_cache(path) == (None, "damaged")


# --- OutputTest / AiBoundaryTest (break test) -------------------------------------------------


def test_braces_in_a_review_stay_text_on_the_page(tmp_path):
    path = write_data(tmp_path, with_first(text="{{discount}} {{rows}} " + with_first()[0]["text"]))
    code, log = run_cli(["demo", "--data", str(path), "--out", str(tmp_path / "out")])
    assert code == 0, log
    page = (tmp_path / "out" / "report.html").read_text(encoding="utf-8")
    assert "{{discount}}" in page and page.count("<table") == 1


def test_the_command_on_the_page_leaves_out_the_out_dir():
    assert demo.shown_command(["--out", "/x/a b", "--today", "2026-11-20"]) == (
        "python -m feedback_crm demo --today 2026-11-20"
    )
    assert demo.shown_command(["--out=/x"]) == "python -m feedback_crm demo"
    # quoted for the reader's shell, so it can be pasted
    assert demo.shown_command(["--data", "my reviews.json", "--out", "o"]) == (
        "python -m feedback_crm demo --data 'my reviews.json'"
    )
    assert demo.shown_command(["--model", "a;b"]) == "python -m feedback_crm demo --model 'a;b'"


def test_claude_output_that_is_not_utf8_is_a_clean_error(tmp_path):
    fake = tmp_path / "claude"
    fake.write_text(
        "#!/bin/sh\ncat > /dev/null\nprintf '\\377\\376{'\nprintf 'error \\202' >&2\nexit 0\n"
    )
    fake.chmod(0o755)
    p = ClaudeCliProvider(
        CallBudget(tmp_path / "calls.jsonl", 2), executable=str(fake), runner=subprocess.run,
        workdir_factory=lambda: str(tmp_path), timeout_s=30,
    )  # fmt: skip
    with pytest.raises(ProviderError):
        p.complete("x")
    assert p.budget.used() == 2


def test_a_model_name_cannot_carry_shell_operators():
    assert cli.model_name("claude-opus-5-5") == "claude-opus-5-5"
    for bad in ("x&echo INJECTED>w2.txt", "a|b", "a b", '"', "%PATH%", ""):
        with pytest.raises(argparse.ArgumentTypeError):
            cli.model_name(bad)
