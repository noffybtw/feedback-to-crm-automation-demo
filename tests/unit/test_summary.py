"""Step 5 summary: numbers from code, the model's text checked against them (ported)."""

from __future__ import annotations

import copy
import json
import re

import pytest
from conftest import (
    DAY,
    GOOD_SUMMARY,
    analyze,
    answering,
    config,
    demo_provider,
    recorded,
    reviews,
    run_demo,
)

from feedback_crm import analysis, report, routing
from feedback_crm.providers import ReplayProvider, append_row, recording_key
from feedback_crm.providers.fake import envelope


@pytest.fixture
def numbers():
    revs, analyses = recorded()
    cfg = config()
    routes = routing.route(revs, analyses, cfg, DAY)
    recurring = routing.recurring_problems(revs, analyses, routes, cfg, DAY)
    return report.summary_numbers(revs, analyses, routes, recurring, cfg["default_team"])


def test_numbers(numbers):
    revs, analyses = recorded()
    n = numbers
    assert n["reviews"] == 15
    assert n["channels"] == {"online": 10, "offline": 5}
    assert n["negative"] == sum(a["sentiment"] == "negative" for a in analyses) == 11
    assert n["negative_pct"] == report.percent(11, 15) == 73
    assert n["average_rating"] == "2.4"
    assert sum(c["reviews"] for c in n["categories"]) == 15
    assert [c["id"] for c in n["urgent"]] == ["R01", "R02", "R03", "R08"]
    assert report.percent(1, 8) == 13  # 12.5 rounds up
    assert "due" not in json.dumps(report.summary_payload(n))


def test_check_summary(numbers):
    payload = report.summary_payload(numbers)
    assert (
        analysis.check_summary(GOOD_SUMMARY, payload)["recommendations"]
        == GOOD_SUMMARY["recommendations"]
    )
    bad = [
        dict(GOOD_SUMMARY, findings=GOOD_SUMMARY["findings"][:2]),
        dict(GOOD_SUMMARY, recommendations=["Only one."]),
        dict(GOOD_SUMMARY, findings=["Negative are 63%.", "a", "b"]),
        dict(GOOD_SUMMARY, findings=["x", "", "y"]),
        dict(GOOD_SUMMARY, extra="key"),
        [],
    ]
    for answer in bad:
        with pytest.raises(analysis.AnalysisError):
            analysis.check_summary(answer, payload)


def test_a_percent_must_be_a_share_computed_by_code(numbers):
    payload = report.summary_payload(numbers)
    assert analysis.computed_percents(payload) == {"73"}
    allowed = set(analysis.NUMBER.findall(analysis.payload_text(payload)))
    assert {"15", "11"} <= allowed  # counts of reviews: in the input, but not a share
    for line in (
        "Negative are 11% of reviews.",
        "15 % of customers complain.",
        "Negative are 11 percent.",
    ):
        with pytest.raises(analysis.AnalysisError, match="not a share computed by the code"):
            analysis.check_summary(dict(GOOD_SUMMARY, findings=[line, "a", "b"]), payload)
    for line in ("Negative are 73% of reviews.", "Negative are 73 percent of reviews."):
        assert (
            analysis.check_summary(dict(GOOD_SUMMARY, findings=[line, "a", "b"]), payload)[
                "findings"
            ][0]
            == line
        )


def test_a_recorded_summary_replays_only_for_the_same_numbers(numbers, tmp_path):
    payload = report.summary_payload(numbers)
    prompt = analysis.build_summary_prompt(payload)
    rows = tmp_path / "envelopes.jsonl"
    env = envelope(json.dumps(GOOD_SUMMARY), "claude-sonnet-5-5")
    append_row(
        rows,
        {
            "run": 1,
            "kind": "summary",
            "prompt_hash": recording_key("claude-sonnet-5-5", prompt),
            "envelope": env,
        },
    )
    replay = ReplayProvider(rows, "claude-sonnet-5-5")
    again = analysis.summarize(payload, replay)
    assert again["valid"] and again["text"] == analysis.check_summary(GOOD_SUMMARY, payload)
    changed = analysis.summarize(dict(payload, reviews=16), replay)
    assert changed["text"] is None and "no recording" in changed["source"]


def test_an_invalid_summary_is_rejected_with_the_reason(numbers):
    payload = report.summary_payload(numbers)
    wrong = dict(GOOD_SUMMARY, findings=["Negative are 63%.", "a", "b"])
    result = analysis.summarize(payload, answering(wrong))
    assert result["text"] is None and not result["valid"]
    assert "number 63 is not in the input numbers" in result["source"]
    with pytest.raises(analysis.AnalysisError):
        analysis.check_summary(wrong, payload)


def test_markdown_with_and_without_the_ai_part(numbers):
    payload = report.summary_payload(numbers)
    md = report.summary_markdown(numbers, analysis.check_summary(GOOD_SUMMARY, payload))
    assert "# Customer feedback 13-20 November 2026: management summary" in md
    assert "1. 11 of 15 reviews are negative." in md
    assert "| R08 E-shop and payments |" in md
    assert "| Finance | Monday 23 November 2026 |" in md
    bare = report.summary_markdown(numbers, None, "fake: summary rejected (x)")
    assert (
        "No AI part: fake: summary rejected (x). The numbers below were computed by code." in bare
    )
    assert "- Average rating: 2.4 of 5" in bare


def test_a_record_run_records_the_analysis_and_checks_the_summary(tmp_path, monkeypatch):
    provider = demo_provider()
    cache = tmp_path / "analysis.json"
    code, out, _ = run_demo(
        tmp_path, "--record", "--cache", str(cache), provider=provider, monkeypatch=monkeypatch
    )
    assert code == 0, out
    assert [kind for kind, _ in provider.calls] == ["analysis", "summary"]
    assert json.loads(cache.read_text(encoding="utf-8"))["reviews"][-1] == "R15"
    assert "saved to the cache" in out


# --- RecordedSummaryTest -> the scripted summary ----------------------------------------------


def test_the_scripted_summary_passes_the_check_and_stays_short(numbers):
    payload = report.summary_payload(numbers)
    result = analysis.summarize(payload, demo_provider())
    assert result["valid"], result["source"]
    assert len(result["text"]["findings"]) == 3 and len(result["text"]["recommendations"]) in (2, 3)
    for line in result["text"]["findings"] + result["text"]["recommendations"]:
        assert "–" not in line and "—" not in line
        words = re.sub(r"\((R\d\d(, )?)+\)", "", line).split()
        assert len(words) <= 25, line


# --- SourceGroupTest --------------------------------------------------------------------------


def test_one_grouping_of_sources_in_the_log_and_the_md(tmp_path):
    code, out, out_dir = run_demo(tmp_path)
    assert code == 0
    assert "   source: review portal 3, Google 3, e-shop 6, store 3\n" in out
    assert report.source_groups(reviews()) == {
        "review portal": 3,
        "Google": 3,
        "e-shop": 6,
        "store": 3,
    }
    md = (out_dir / "management-summary.md").read_text(encoding="utf-8")
    assert "- Sources: review portal 3, Google 3, e-shop 6, store 3\n" in md


# --- AiBoundaryTest (break test) --------------------------------------------------------------


def test_a_pipe_in_an_ai_summary_cannot_add_a_table_row():
    revs = reviews()
    analyses = copy.deepcopy(analyze(revs)["analyses"])
    urgent = next(a for a in analyses if a["urgency"] == "high")
    urgent["summary"] = "Parcel missing | R99 Fraud | Finance | now"
    cfg = config()
    routes = routing.route(revs, analyses, cfg, DAY)
    recurring = routing.recurring_problems(revs, analyses, routes, cfg, DAY)
    md = report.summary_markdown(
        report.summary_numbers(revs, analyses, routes, recurring, "Customer care"), None
    )
    row = next(line for line in md.splitlines() if line.startswith(f"| {urgent['id']} "))
    assert row.count("|") == 5, row


def test_flagged_counts_a_fallback_item_and_a_past_model_date():
    revs, analyses = (copy.deepcopy(x) for x in recorded())
    cfg = config()
    analyses[9] = analysis.fallback_analysis(revs[9], "missing from the answer")  # R10
    analyses[13]["due_date"] = "2026-11-02"  # R14, a model date in the past
    routes = routing.route(revs, analyses, cfg, DAY)
    flagged = [t["id"] for t in routes if t["flags"]]
    assert flagged == ["R10", "R14", "R15"]  # R15: the injection guard
    assert [t["id"] for t in routes if t["warning"]] == []  # no config warning among them
    recurring = routing.recurring_problems(revs, analyses, routes, cfg, DAY)
    n = report.summary_numbers(revs, analyses, routes, recurring, cfg["default_team"])
    assert n["flagged"] == 3
