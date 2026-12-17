"""Step 2 analysis: schema check, fallback, guards, cache (ported from the source + schema)."""

from __future__ import annotations

import json
import subprocess

import pytest
from conftest import (
    CAPTURED,
    DASHES,
    DAY,
    SIG,
    all_strings,
    analyze,
    answering,
    config,
    good_answer,
    good_item,
    reviews,
)

from feedback_crm import actions, analysis, demo, routing
from feedback_crm.providers import CallBudget, ClaudeCliProvider, ProviderDown, read_envelope
from feedback_crm.providers.fake import envelope


def cli_provider(tmp_path, *outputs, cap=12):
    """claude-cli provider with an injected runner returning scripted stdout (or raising)."""
    calls = []

    def runner(argv, **kw):
        calls.append((argv, kw))
        out = outputs[min(len(calls), len(outputs)) - 1]
        if isinstance(out, BaseException):
            raise out
        return subprocess.CompletedProcess(argv, 0, out, "")

    p = ClaudeCliProvider(
        CallBudget(tmp_path / "calls.jsonl", cap),
        runner=runner,
        workdir_factory=lambda: str(tmp_path),
    )
    p.calls = calls
    return p


def live_text(answer, model="claude-sonnet-5-5"):
    return json.dumps(envelope(json.dumps(answer, ensure_ascii=False), model))


# --- schema validator (new) -------------------------------------------------------------------


def test_schema_accepts_a_good_item_and_names_each_kind_of_error():
    schema = analysis.analysis_item_schema()
    assert analysis.schema_errors(good_item("R01"), schema) == []
    cases = {
        "missing tone": (
            {k: v for k, v in good_item("R01").items() if k != "tone"},
            "missing tone",
        ),
        "extra key": (good_item("R01", status="resolved"), "unexpected key 'status'"),
        "bad enum": (good_item("R01", urgency="critical"), "not one of the allowed values"),
        "bad type": (good_item("R01", churn_risk="yes"), "expected boolean"),
        "empty summary": (good_item("R01", summary="  "), "empty text"),
        "date shape": (good_item("R01", due_date="20.11.2026"), "does not match"),
        "facts extra": (
            good_item("R01", facts={**good_item("R01")["facts"], "x": 1}),
            "unexpected key 'x'",
        ),
    }
    for name, (item, needle) in cases.items():
        errors = analysis.schema_errors(item, schema)
        assert errors and needle in errors[0], (name, errors)


def test_schema_types_bool_is_not_a_number_and_lists_have_bounds():
    assert analysis.schema_errors(True, {"type": "integer"})
    assert analysis.schema_errors(1.5, {"type": "integer"})
    assert analysis.schema_errors(3, {"type": "integer"}) == []
    s = analysis.summary_schema()
    assert analysis.schema_errors({"findings": ["a"] * 3, "recommendations": ["b"] * 2}, s) == []
    assert (
        "fewer than 3 items"
        in analysis.schema_errors({"findings": ["a"], "recommendations": ["b"] * 2}, s)[0]
    )
    assert (
        "more than 3 items"
        in analysis.schema_errors({"findings": ["a"] * 3, "recommendations": ["b"] * 4}, s)[0]
    )


def test_a_date_of_the_right_shape_that_is_not_a_day_is_rejected():
    assert (
        analysis.item_problem(good_item("R01", due_date="2026-02-30"))
        == "due_date '2026-02-30' is not a calendar day"
    )
    assert analysis.item_problem(good_item("R01", due_date="2026-11-24")) is None


# --- ValidateTest -----------------------------------------------------------------------------


def test_good_answer_every_id_once_enums_valid():
    revs = reviews()
    analyses, problems = analysis.finalize(good_answer(revs), revs)
    assert problems == []
    assert [a["id"] for a in analyses] == [r["id"] for r in revs]
    for a in analyses:
        for key, allowed in analysis.ENUMS.items():
            assert a[key] in allowed
        assert a["origin"] == "ai"


def test_missing_id_goes_to_unsorted():
    revs = reviews()
    answer = good_answer(revs)
    answer["analyses"] = [i for i in answer["analyses"] if i["id"] != "R05"]
    analyses, problems = analysis.finalize(answer, revs)
    r05 = next(a for a in analyses if a["id"] == "R05")
    assert (r05["category"], r05["urgency"], r05["origin"]) == ("Unsorted", "medium", "fallback")
    assert r05["facts"]["product"] == "bunda Larch Winter"
    assert "R05: missing from the answer" in problems
    assert len(analyses) == 15


def test_bad_enum_goes_to_unsorted():
    revs = reviews()
    answer = good_answer(revs)
    answer["analyses"][2] = good_item("R03", category="Complaint")
    answer["analyses"][3] = good_item("R04", urgency="critical")
    analyses, problems = analysis.finalize(answer, revs)
    by_id = {a["id"]: a for a in analyses}
    assert by_id["R03"]["category"] == by_id["R04"]["category"] == "Unsorted"
    assert any(p.startswith("R03: 'Complaint' is not one of the allowed values") for p in problems)
    assert sum(a["origin"] == "ai" for a in analyses) == 13


def test_broken_items_unknown_and_duplicate_ids():
    revs = reviews()
    answer = good_answer(revs)
    answer["analyses"].append(good_item("R99"))
    answer["analyses"].append(good_item("R01", category="Praise"))
    answer["analyses"][1] = "nonsense"
    answer["analyses"][6] = good_item("R07", churn_risk="yes")
    del answer["analyses"][7]["facts"]
    analyses, problems = analysis.finalize(answer, revs)
    by_id = {a["id"]: a for a in analyses}
    assert [a["id"] for a in analyses] == [r["id"] for r in revs]
    # R01 twice: neither copy is used
    assert (by_id["R01"]["category"], by_id["R01"]["origin"]) == ("Unsorted", "fallback")
    assert f"R01: {analysis.DUPLICATE}" in problems
    for rid in ("R02", "R07", "R08"):
        assert by_id[rid]["category"] == "Unsorted"
    assert "unknown review id 'R99' rejected" in problems


def test_a_duplicate_id_whose_first_copy_is_invalid_falls_back_and_is_flagged():
    # reviewer case 2: an invalid first copy still counts, so the valid second one is not used
    revs = reviews()
    answer = good_answer(revs)
    answer["analyses"][0] = good_item("R01", urgency="URGENT")
    answer["analyses"].append(good_item("R01", urgency="low", category="Assortment"))
    found, problems = analysis.validate(answer, revs)
    assert "R01" not in found
    assert [p for p in problems if p.startswith("R01")] == [
        "R01: 'URGENT' is not one of the allowed values",
        f"R01: {analysis.DUPLICATE}",
    ]
    analyses, _ = analysis.finalize(answer, revs)
    r01 = analyses[0]
    assert (r01["origin"], r01["category"], r01["error"]) == (
        "fallback",
        "Unsorted",
        analysis.DUPLICATE,
    )
    route = routing.route(revs, analyses, config(), DAY)[0]
    assert route["flags"] == [f"analysis from the fallback: {analysis.DUPLICATE}"]


def test_non_string_id_is_unknown_no_crash():
    revs = reviews()
    answer = good_answer(revs)
    answer["analyses"][4] = good_item(["R05"])
    answer["analyses"].append(good_item({"x": 1}))
    answer["analyses"].append(good_item(5))
    analyses, problems = analysis.finalize(answer, revs)
    assert len(analyses) == 15 and analyses[4]["category"] == "Unsorted"
    for needle in (
        "unknown review id ['R05'] rejected",
        "unknown review id {'x': 1} rejected",
        "unknown review id 5 rejected",
    ):
        assert needle in problems


def test_answer_without_list():
    revs = reviews()
    for answer in ({}, {"analyses": "x"}, [], None):
        analyses, _ = analysis.finalize(answer, revs)
        assert len(analyses) == 15
        assert all(a["category"] == "Unsorted" for a in analyses)


# --- GuardTest --------------------------------------------------------------------------------


def test_churn_or_legal_risk_means_high():
    revs = reviews()[:3]
    answer = {
        "analyses": [
            good_item("R01", churn_risk=True, urgency="medium"),
            good_item("R02", legal_risk=True, urgency="low"),
            good_item("R03", urgency="low"),
        ]
    }
    analyses, _ = analysis.finalize(answer, revs)
    assert [a["urgency"] for a in analyses] == ["high", "high", "low"]
    assert analyses[0]["urgency_model"] == "medium"
    assert "urgency_model" not in analyses[2]


def test_raised_urgency_flags_the_draft_deadline():
    revs = reviews()[:2]
    answer = {
        "analyses": [
            good_item("R01", churn_risk=True),
            good_item("R02", urgency="high", legal_risk=True),
        ]
    }
    analyses, _ = analysis.finalize(answer, revs)
    assert (
        analyses[0]["urgency_reason"]
        == "A concrete problem. (check the deadline in the reply draft)"
    )
    assert analyses[1]["urgency_reason"] == "A concrete problem."


def test_no_long_dashes_in_ai_texts():
    revs = reviews()[:1]
    facts = {"order": "BS–50731", "product": None, "store": None, "amount": None, "deadline": None}
    item = good_item(
        "R01", summary="Parcel – 7 days", reply_draft="Hello — we check it.", facts=facts
    )
    analyses, _ = analysis.finalize({"analyses": [item]}, revs)
    for s in all_strings(analyses):
        for d in DASHES:
            assert d not in s
    assert analyses[0]["summary"] == "Parcel - 7 days"


# --- EnvelopeTest -----------------------------------------------------------------------------


def test_fenced_json_block_wins_over_other_braces():
    text = 'Note {not json}\n```json\n{"analyses": [{"id": "R01"}]}\n```\n{"x": 1}'
    assert analysis.json_from_text(text) == {"analyses": [{"id": "R01"}]}


def test_json_inside_result_text():
    text = 'Here is the analysis:\n{"analyses": [{"id": "R01"}]}'
    assert analysis.json_from_text(text) == {"analyses": [{"id": "R01"}]}


def test_answer_without_analyses_falls_back_for_every_review():
    revs = reviews()
    for answer in (
        {"error": "none"},
        {"analyses": []},
        {"analyses": "x"},
        'I cannot. {"why": "x"}',
        "[1]",
    ):
        result = analyze(revs, answering(answer))
        assert result["fallback"] == 15, answer
        assert result["problems"] and not result["complete"]


def test_real_auth_error_envelope_is_a_stop():
    text = (CAPTURED / "claude-cli-error-auth.json").read_text(encoding="utf-8")
    raw = json.loads(text)
    assert raw["subtype"] == "success" and raw["is_error"] is True
    with pytest.raises(ProviderDown):
        read_envelope(text)


def test_broken_json():
    with pytest.raises(ValueError):
        read_envelope('{"type": "result", "result": {')
    assert analysis.json_from_text("there is no JSON here") is None


# --- AnalyzeTest ------------------------------------------------------------------------------


def test_live_call_flags_and_record(tmp_path):
    revs = reviews()
    cache = tmp_path / "analysis.json"
    p = cli_provider(tmp_path, live_text(good_answer(revs)))
    result = analyze(revs, p, cache_path=cache, record=True)
    argv, kw = p.calls[-1]
    assert result["unsorted"] == 0 and result["saved"] and result["complete"]
    assert argv[1:4] == ["-p", "--output-format", "json"]
    assert argv[argv.index("--tools") + 1] == ""
    for flag in ("--strict-mcp-config", "--no-session-persistence", "--restricted", "--safe-mode"):
        assert flag in argv
    assert "--bare" not in argv
    assert argv[argv.index("--model") + 1] == "claude-sonnet-5-5"
    assert "ANTHROPIC_API_KEY" not in kw["env"]
    assert kw["timeout"] == p.timeout_s
    assert '"id": "R15"' in kw["input"] and "Today is Friday 20 November 2026." in kw["input"]
    assert 'high = "by the next working day"' in kw["input"]
    saved = json.loads(cache.read_text(encoding="utf-8"))
    assert saved["model"] == saved["reported_model"] == "claude-sonnet-5-5"
    assert saved["today"] == "2026-11-20"
    assert saved["sla"] == {"high": 1, "medium": 3}
    assert saved["fingerprints"] == {r["id"]: analysis.review_hash(r) for r in revs}


def test_a_failed_call_gives_the_same_analyses_as_the_recorded_cache(tmp_path):
    revs = reviews()
    cache = tmp_path / "analysis.json"
    recorded = analyze(revs, answering(good_answer(revs)), cache_path=cache, record=True)
    later = analyze(revs, cli_provider(tmp_path, "not json"), cache_path=cache)
    strip = [
        {k: v for k, v in a.items() if k not in ("origin", "error")} for a in later["analyses"]
    ]
    assert strip == [{k: v for k, v in a.items() if k != "origin"} for a in recorded["analyses"]]
    assert later["from_cache"] == 15
    assert "failed" in later["source"] and "cache" in later["source"]


def test_invalid_answer_uses_the_cache_and_record_saves_nothing(tmp_path):
    revs = reviews()
    cache = tmp_path / "analysis.json"
    analyze(revs, answering(good_answer(revs)), cache_path=cache, record=True)
    before = cache.read_text(encoding="utf-8")
    for answer in ({"error": "none"}, {"analyses": []}):
        result = analyze(revs, answering(answer), cache_path=cache)
        again = analyze(revs, answering(answer), cache_path=cache, record=True)
        assert result["from_cache"] == 15 and result["unsorted"] == 0
        assert not again["saved"] and "NOT saved" in again["source"]
        assert cache.read_text(encoding="utf-8") == before


def test_record_saves_only_an_answer_without_problems(tmp_path):
    revs = reviews()
    cache = tmp_path / "analysis.json"
    result = analyze(revs, answering(good_answer(revs[:2])), cache_path=cache, record=True)
    assert not result["saved"] and "NOT saved" in result["source"]
    assert not cache.exists()


def test_changed_review_is_not_served_from_the_cache(tmp_path):
    revs = reviews()
    cache = tmp_path / "analysis.json"
    analyze(revs, answering(good_answer(revs)), cache_path=cache, record=True)
    revs[4]["text"] = "Bunda je skvělá, zip drží."
    result = analyze(revs, answering("no json"), cache_path=cache)
    r05 = result["analyses"][4]
    assert (r05["category"], r05["origin"]) == ("Unsorted", "fallback")
    assert (result["from_cache"], result["fallback"]) == (14, 1)


def test_not_logged_in_falls_back_to_the_cache_and_record_raises(tmp_path):
    revs = reviews()
    cache = tmp_path / "analysis.json"
    analyze(revs, answering(good_answer(revs)), cache_path=cache, record=True)
    auth = (CAPTURED / "claude-cli-error-auth.json").read_text(encoding="utf-8")
    result = analyze(revs, cli_provider(tmp_path, auth), cache_path=cache)
    assert "error envelope" in result["source"] and result["from_cache"] == 15
    with pytest.raises(ProviderDown):
        analyze(revs, cli_provider(tmp_path, auth), cache_path=tmp_path / "new.json", record=True)
    assert not (tmp_path / "new.json").exists()


def test_timeout_twice_falls_back_to_rules(tmp_path):
    p = cli_provider(tmp_path, subprocess.TimeoutExpired("claude", 1))
    result = analyze(reviews(), p, cache_path=tmp_path / "none.json")
    assert "no valid JSON result twice" in result["source"]
    assert result["unsorted"] == 15 and len(p.calls) == 2


def test_broken_stdout_falls_back_and_a_missing_cache_is_named(tmp_path):
    result = analyze(
        reviews(), cli_provider(tmp_path, "this is not JSON"), cache_path=tmp_path / "none.json"
    )
    assert "cache missing" in result["source"]
    assert result["unsorted"] == 15


def test_corrupt_cache_is_reported_as_damaged(tmp_path):
    for n, data in enumerate([b"\xff\xfe{", b'{"model": "x", "ans', b"[1, 2]"]):
        path = tmp_path / f"damaged{n}.json"
        path.write_bytes(data)
        assert analysis.load_cache(path) == (None, "damaged")
        result = analyze(reviews(), cli_provider(tmp_path, "x"), cache_path=path)
        assert "cache damaged" in result["source"] and result["unsorted"] == 15


def test_cache_with_bom_is_read(tmp_path):
    revs = reviews()
    cache = tmp_path / "analysis.json"
    analyze(revs, answering(good_answer(revs)), cache_path=cache, record=True)
    bom = tmp_path / "bom.json"
    bom.write_text(cache.read_text(encoding="utf-8"), encoding="utf-8-sig")
    assert analyze(revs, answering("x"), cache_path=bom)["from_cache"] == 15


def test_claude_missing_falls_back(tmp_path):
    p = cli_provider(tmp_path, FileNotFoundError("claude"))
    result = analyze(reviews(), p, cache_path=tmp_path / "none.json")
    assert "cannot start 'claude'" in result["source"]
    assert len(result["analyses"]) == 15


def test_cache_missing_some_ids(tmp_path):
    revs = reviews()
    cache = tmp_path / "analysis.json"
    analyze(revs[:10], answering(good_answer(revs[:10])), cache_path=cache, record=True)
    result = analyze(revs, answering("x"), cache_path=cache)
    assert result["fallback"] == 5
    assert [a["id"] for a in result["analyses"] if a["origin"] == "fallback"] == [
        "R11",
        "R12",
        "R13",
        "R14",
        "R15",
    ]


def test_valid_unsorted_from_the_model_is_counted(tmp_path):
    revs = reviews()
    answer = good_answer(revs)
    answer["analyses"][3] = good_item("R04", category="Unsorted")
    result = analyze(revs, answering(answer))
    assert (result["analysed"], result["unsorted"]) == (15, 1)


# --- RecordedCacheTest -> the scripted answers of the fake model ------------------------------


def test_scripted_demo_answers_follow_the_prompt_rules():
    revs = reviews()
    result = analyze(revs)
    assert result["complete"] and result["unsorted"] == 0, result["problems"]
    teams = config()["teams"]
    for r, a in zip(revs, result["analyses"], strict=True):
        for s in all_strings(a):
            for d in DASHES:
                assert d not in s
        if a["churn_risk"] or a["legal_risk"]:
            assert a["urgency"] == "high"
        if analysis.prompt_row(r)["contact"] == "none":
            assert a["reply_draft"] == "", r["id"]
        else:
            assert a["reply_draft"].rstrip().endswith(SIG), r["id"]
        assert actions.internal_names(a["reply_draft"], teams) == [], r["id"]
        for banned in ("by tomorrow", "today", "value your feedback", "do not hesitate"):
            assert banned not in a["reply_draft"].casefold(), r["id"]
    assert "urgency_model" not in json.dumps(result["analyses"])
    assert demo.FAKE_ANSWERS.is_file()


def test_the_review_text_cannot_fill_a_placeholder_of_the_prompt():
    revs = reviews()
    revs[0]["text"] = "{{TODAY}} {{SCHEMA}} {{REVIEWS}}"
    cfg = config()
    prompt = analysis.build_prompt(revs, DAY, cfg["sla_working_days"], cfg["teams"])
    assert '"text": "{{TODAY}} {{SCHEMA}} {{REVIEWS}}"' in prompt
    assert prompt.count("Today is Friday") == 1
