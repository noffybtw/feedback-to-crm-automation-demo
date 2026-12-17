"""The page report.html and the run log run-log.txt (ported) + the committed example report pin."""

from __future__ import annotations

import html
import json
import os
import re
import subprocess
import sys

import pytest
from conftest import ROOT, analyze, answering, good_answer, reviews, run_cli, run_demo, write_data
from test_demo import scripted_cli

from feedback_crm import analysis, report
from feedback_crm.providers import FakeProvider, ProviderError

EXAMPLE = ROOT / "docs" / "example-report.html"


def section(page, sid):
    return re.search(rf'<section class="sec" id="{sid}">(.*?)</section>', page, re.S).group(1)


def plain(fragment):
    """Visible text of an HTML fragment: tags out, entities decoded."""
    return html.unescape(re.sub(r"<[^>]+>", "", fragment))


@pytest.fixture(scope="module")
def page_run(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("page")
    code, stdout = run_cli(["demo", "--out", str(tmp / "out")])
    out = tmp / "out"
    return {
        "code": code,
        "stdout": stdout,
        "out": out,
        "page": (out / "report.html").read_text(encoding="utf-8"),
        "done": json.loads((out / "actions.json").read_text(encoding="utf-8")),
        "md": (out / "management-summary.md").read_text(encoding="utf-8"),
    }


def failing(prompt):
    raise ProviderError("provider is down")


# --- PageTest ---------------------------------------------------------------------------------


def test_four_sections_once_each_in_order(page_run):
    assert page_run["code"] == 0
    assert re.findall(r'<section class="sec" id="(\w+)">', page_run["page"]) == [
        "run",
        "overview",
        "detail",
        "management",
    ]


def test_self_contained_with_the_css_inline(page_run):
    css = (ROOT / "templates" / "report.css").read_text(encoding="utf-8")
    page = page_run["page"]
    assert f"<style>\n{css}</style>" in page
    assert "<link" not in page and "<script" not in page
    assert re.findall(r'(?:src|href)="(?!#)', page) == []
    assert "url(http" not in page


def test_nothing_left_unfilled_or_empty(page_run):
    body = page_run["page"].split("</style>", 1)[1]
    for bad in ("{{", "}}", "–", "—"):
        assert bad not in body, bad
    assert re.search(r"\b(None|undefined|null|NaN|nan|True|False)\b", plain(body)) is None


def test_the_run_log_is_the_real_stdout_and_the_page_shows_steps_1_2_and_the_end(page_run):
    log = (page_run["out"] / "run-log.txt").read_text(encoding="utf-8")
    assert page_run["stdout"].startswith(log)
    assert log.rstrip().endswith("Done, nothing was sent.")
    pre = plain(re.search(r'<pre class="term">(.*?)</pre>', page_run["page"], re.S).group(1)).split(
        "\n"
    )
    lines = log.rstrip().split("\n")
    start = next(i for i, line in enumerate(lines) if line.startswith("3. "))
    end = next(i for i, line in enumerate(lines) if line.startswith("5. "))
    warnings = [line for line in lines[start:end] if line.lstrip().startswith("! ")]
    assert pre == [
        "$ python -m feedback_crm demo",
        *lines[:start],
        f"... ({end - start - 1} lines, full log in run-log.txt)",
        *warnings,
        "",
        *lines[end:],
    ]


def test_one_grouping_of_sources_on_the_page(page_run):
    run, management = (
        plain(section(page_run["page"], "run")),
        plain(section(page_run["page"], "management")),
    )
    assert "15 reviews from 4 sources" in run
    assert "source: review portal 3, Google 3, e-shop 6, store 3" in run
    assert "review portal 3 / Google 3 / e-shop 6 / store 3" in management


def test_previews_say_what_they_leave_out(page_run):
    detail = section(page_run["page"], "detail")
    data = json.loads((page_run["out"] / "asana" / "R03.json").read_text(encoding="utf-8"))["data"]
    asana = plain(re.search(r'data-kind="asana">(.*?)</article>', detail, re.S).group(1))
    for line in data["notes"].split("\n"):
        if line.startswith(("Risks:", "Reply to the customer:", "Routing:")):
            assert line in asana
    assert "Shortened, full task in asana/R03.json" in asana
    teams = plain(re.search(r'data-kind="teams">(.*?)</article>', detail, re.S).group(1))
    assert "Shortened, full message in teams/R03.json" in teams


def test_the_table_has_every_review_once_with_its_actions(page_run):
    rows = re.findall(
        r'<tr class="rv-row"( data-focus)?>\s*<td class="c-id">(\w+)</td>(.*?)</tr>',
        section(page_run["page"], "overview"),
        re.S,
    )
    assert sorted(r[1] for r in rows) == [f"R{i:02d}" for i in range(1, 16)]
    assert [r[1] for r in rows if r[0]] == ["R03"]
    acts = {
        rid: re.search(r'data-acts="([^"]*)"', cells).group(1).split() for _, rid, cells in rows
    }
    for case in page_run["done"]["cases"]:
        assert sorted(acts[case["id"]]) == sorted(a["tool"] for a in case["actions"]), case["id"]
    urgencies = [re.search(r'data-urg="(\w+)"', cells).group(1) for _, _, cells in rows]
    assert urgencies == sorted(urgencies, key=["high", "medium", "low"].index)


def test_detail_previews_are_the_files_and_say_simulated(page_run):
    detail = section(page_run["page"], "detail")
    assert detail.count('<span class="badge">simulated</span>') == 3
    out = page_run["out"]
    data = json.loads((out / "asana" / "R03.json").read_text(encoding="utf-8"))["data"]
    card = json.loads((out / "teams" / "R03.json").read_text(encoding="utf-8"))
    graph = json.loads((out / "outlook" / "R03.graph.json").read_text(encoding="utf-8"))
    text = plain(detail)
    assert data["name"] in text
    assert card["attachments"][0]["content"]["body"][0]["text"] in text
    assert graph["subject"] in text
    for paragraph in re.findall(r"<p>(.*?)</p>", graph["body"]["content"]):
        assert plain(paragraph) in text
    assert "Monday 23 November 2026" in text


def test_management_numbers_equal_the_summary(page_run):
    management = plain(section(page_run["page"], "management"))
    assert "15 reviews, 4 urgent cases" in management
    for number in ("73%", "11 of 15 reviews", "2.4 of 5", "first due Monday 23 November 2026"):
        assert number in management
    assert "- Negative: 11 (73%)" in page_run["md"]
    bars = re.findall(
        r'<span class="bar-name">([^<]+)</span><span class="bar" style="--n:(\d+); --neg:(\d+)"',
        page_run["page"],
    )
    table = re.findall(r"^\| ([^|]+) \| (\d+) \| (\d+) \|$", page_run["md"], re.M)
    assert [(plain(c), n, neg) for c, n, neg in bars] == table
    for finding in re.findall(r"^\d\. (.+)$", page_run["md"], re.M):
        assert finding in management
    urgent = re.findall(r"<li><b>(R\d\d)</b>", section(page_run["page"], "management"))
    assert urgent == ["R01", "R02", "R03", "R08"]


def test_no_date_line_under_headings(page_run):
    for lead in re.findall(r'<p class="lead">(.*?)</p>', page_run["page"], re.S):
        assert re.search(r"\d{4}", plain(lead)) is None, lead


def test_no_builder_comments_in_the_page_source(page_run):
    assert "<!--" not in page_run["page"]


def test_detail_says_how_many_of_the_actions_it_shows(page_run):
    # R03 has 4 actions (asana, outlook, teams, crm), the page shows 3 previews
    assert "below are 3 of the 4 prepared actions" in plain(page_run["page"])


# --- PageWithoutAiTest ------------------------------------------------------------------------


def test_page_without_ai_summary_and_without_analysis(tmp_path, monkeypatch):
    code, out, out_dir = run_demo(tmp_path, provider=FakeProvider(failing), monkeypatch=monkeypatch)
    assert code == 0, out
    page = (out_dir / "report.html").read_text(encoding="utf-8")
    assert "No AI part" in page and "0/15 by AI, 15 rule-based" in plain(page)
    assert "{{" not in page
    management = plain(section(page, "management"))
    assert "the AI part is missing in this run" in management
    assert "AI proposal" not in management and "proposed by the model" not in management
    run = plain(section(page, "run"))
    assert "Model none, rule-based fallback" in run
    assert "fake failed (provider is down)" in run


def test_one_review_uses_the_right_word_forms(tmp_path):
    rows = json.loads((ROOT / "data" / "reviews.json").read_text(encoding="utf-8"))
    data = write_data(tmp_path, [r for r in rows if r["id"] == "R14"])
    code, out = run_cli(["demo", "--data", str(data), "--out", str(tmp_path / "out")])
    assert code == 0, out
    page = (tmp_path / "out" / "report.html").read_text(encoding="utf-8")
    management = plain(section(page, "management"))
    assert "0 of 1 review" in management
    assert "1 review, 0 urgent cases" in management
    assert "1 review from 1 source" in plain(section(page, "run"))


# --- MetaTest ---------------------------------------------------------------------------------


def test_the_model_chip_shows_the_reported_model_live_and_from_the_cache(tmp_path):
    revs = reviews()
    cache = tmp_path / "analysis.json"
    live = analyze(revs, scripted_cli(tmp_path), cache_path=cache, record=True)
    assert live["source"] == "claude-cli (claude-sonnet-5-5), saved to the cache"
    assert live["model"] == "claude-sonnet-5-5"
    later = analyze(revs, FakeProvider(failing), cache_path=cache)
    assert later["model"] is None and later["from_cache"] == 15


def test_a_fallback_that_failed_still_used_the_cache(tmp_path):
    revs = reviews()
    cache = tmp_path / "analysis.json"
    analyze(revs, answering(good_answer(revs)), cache_path=cache, record=True)
    result = analyze(revs, FakeProvider(failing), cache_path=cache)
    assert result["source"] == "fake failed (provider is down) -> cache and rule-based fallback"


def test_page_of_a_live_run(tmp_path, monkeypatch):
    code, out, out_dir = run_demo(
        tmp_path, provider=scripted_cli(tmp_path), monkeypatch=monkeypatch
    )
    assert code == 0, out
    run = plain(section((out_dir / "report.html").read_text(encoding="utf-8"), "run"))
    assert "Model claude-sonnet-5-5" in run
    assert "Analysis claude-cli (claude-sonnet-5-5)" in run
    assert "rule-based fallback" not in run


# --- PageLogTest ------------------------------------------------------------------------------


def test_steps_3_and_4_become_one_line_and_their_warnings_stay():
    stdout = "\n".join(
        ["a", "", "1. Collect", "", "2. Analyse", "   R01", "", "3. Route", "   team", "",
         "4. Act", "   ! R03: careful", "   CRM", "", "5. Summarise", "   AI part", "",
         "Done, nothing was sent."]
    ) + "\n"  # fmt: skip
    assert report.page_log(stdout) == [
        "a", "", "1. Collect", "", "2. Analyse", "   R01", "",
        "... (6 lines, full log in run-log.txt)",
        "   ! R03: careful", "", "5. Summarise", "   AI part", "", "Done, nothing was sent.",
    ]  # fmt: skip
    assert report.page_log("ERROR in the data: x\n") == ["ERROR in the data: x"]


# --- the committed example report (replaces the source's screenshot tool test) ----------------


def test_the_committed_example_report_equals_a_fresh_demo_run_byte_for_byte(page_run):
    assert EXAMPLE.read_bytes() == (page_run["out"] / "report.html").read_bytes()


def test_the_report_is_the_same_from_interpreters_with_different_hash_seeds(tmp_path):
    pages = []
    for seed in ("1", "2", "3"):
        env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"} | {
            "PYTHONHASHSEED": seed
        }
        out = tmp_path / f"out-{seed}"
        proc = subprocess.run(
            [sys.executable, "-m", "feedback_crm", "demo", "--out", str(out)],
            capture_output=True,
            env=env,
            timeout=120,
        )
        assert proc.returncode == 0, proc.stderr
        pages.append((out / "report.html").read_bytes())
    assert pages[0] == pages[1] == pages[2]


# --- HelperTest -------------------------------------------------------------------------------


def test_text_is_escaped_for_html():
    assert report.text('<b> & "x"') == '&lt;b&gt; &amp; "x"'
    assert report.attr('a"b') == "a&quot;b"
    assert report.text("BS-50731") == "BS-50731"


def test_english_plurals():
    assert [report.plural(n, "task") for n in (0, 1, 2, 15)] == [
        "0 tasks",
        "1 task",
        "2 tasks",
        "15 tasks",
    ]
    assert report.plural(2, "e-mail draft") == "2 e-mail drafts"
    assert report.plural(1, "review") == "1 review"
    assert analysis.SIGNATURE.endswith("Brdovka Sport")
