"""Step 4 actions: payload limits, mail layout, customer texts without team names (ported)."""

from __future__ import annotations

import copy
import email
import json
from email import policy

from conftest import (
    DASHES,
    DAY,
    SIG,
    analyze,
    answering,
    config,
    files,
    flow,
    good_item,
    recorded,
    reviews,
    run_demo,
)

from feedback_crm import actions, analysis, routing

# --- PayloadTest ------------------------------------------------------------------------------


def test_teams_card_stays_under_the_limit_with_long_texts(tmp_path):
    revs, analyses = (copy.deepcopy(x) for x in recorded())
    revs[0]["text"] = "A long review text. " * 3000
    analyses[0]["summary"] = "A long summary. " * 3000
    for a in analyses:
        a["sentiment"], a["category"] = "negative", "Delivery"
    _, recurring, _ = flow(revs, analyses, tmp_path)
    assert max(len(p["reviews"]) for p in recurring) == 15
    for path in files(tmp_path, "teams/*.json"):
        assert len(path.read_bytes()) < actions.TEAMS_LIMIT, path.name


def test_a_long_paragraph_stays_under_the_rfc_line_limit():
    text = actions.mail_text(
        "Hello Ms Pospěchová,\n" + "a long sentence about the refund " * 80 + f"\n{SIG}"
    )
    raw = actions.eml_draft(
        "Subject", text, {"name": "Iva Pospěchová", "email": "iva@example.com"}, DAY
    )
    assert max(len(line) for line in raw.split(b"\r\n")) <= 76  # QP limit, far under 998
    msg = email.message_from_bytes(raw, policy=policy.default)
    assert msg.get_content().replace("\r\n", "\n") == text
    assert text.splitlines()[1] == ""


def test_mail_text_keeps_a_draft_already_laid_out():
    laid_out = f"Hello,\n\nthank you.\n\n{SIG}\n"
    assert actions.mail_text(laid_out) == laid_out
    assert actions.mail_text(f"Hello,\nthank you.\n{SIG}") == laid_out
    one_per_line = (
        f"Hello Mr Šťovík,\nwe are sorry.\nWe check the claim.\n\nSecond paragraph.\n{SIG}"
    )
    assert actions.mail_text(one_per_line) == (
        f"Hello Mr Šťovík,\n\nwe are sorry. We check the claim.\n\nSecond paragraph.\n\n{SIG}\n"
    )


def test_long_dashes_from_the_data_never_reach_the_out_dir(tmp_path):
    revs, analyses = recorded()
    revs = copy.deepcopy(revs)
    revs[1]["text"] = "Boty – špatná velikost — rychle prosím."
    revs[1]["order"] = "BS–50731"
    flow(revs, analyses, tmp_path)
    for path in files(tmp_path):
        text = path.read_bytes().decode("utf-8")
        for d in DASHES:
            assert d not in text, path


# --- CustomerTextTest -------------------------------------------------------------------------

BAD = [
    "the Logistics team will write to you",
    "Warranty claims took over the case",
    "we pass it to the Purchasing department",
    "colleagues from the E-commerce team",
]
GOOD = [
    "We will check your claim",
    "at our Millpond store",
    SIG,
    "We will pass your praise on to our colleagues at the Millpond store.",
]


def test_team_names_are_found_and_the_company_voice_is_not():
    teams = config()["teams"]
    for sample in BAD:
        assert actions.internal_names(sample, teams), sample
    for sample in GOOD:
        assert actions.internal_names(sample, teams) == [], sample
    assert actions.internal_names("the Warranty claims team took over", teams) == [
        "Warranty claims",
        "team",
    ]
    # The signature is the company only as its own line, not inside a sentence.
    assert actions.internal_names(f"{SIG} writes to you", teams) == ["Customer care"]


def test_a_draft_naming_a_team_is_held_and_warned_by_id(tmp_path):
    revs = reviews()
    draft = f"Hello Mr Šťovík,\nthe Warranty claims team took over the case.\n{SIG}"
    answer = {
        "analyses": [
            good_item(r["id"], reply_draft=draft) if r["id"] == "R03" else good_item(r["id"])
            for r in revs
        ]
    }
    analyses, _ = analysis.finalize(answer, revs)
    _, _, done = flow(revs, analyses, tmp_path)
    assert [w for w in done["warnings"] if w.startswith("R")] == [
        "R03: the text for the customer names an internal team (Warranty claims, team), "
        "rewrite before sending"
    ]
    note = f"({actions.HOLD_NOTE})"
    held = json.loads((tmp_path / "asana" / "R03.json").read_text(encoding="utf-8"))["data"][
        "notes"
    ]
    assert note in held
    for other in ("R01", "R05"):
        assert note not in (tmp_path / "asana" / f"{other}.json").read_text(encoding="utf-8")
    assert "-> Logistics" in (tmp_path / "asana" / "R01.json").read_text(
        encoding="utf-8"
    )  # internal texts keep names


def test_the_run_log_shows_the_warning(tmp_path, monkeypatch):
    revs = reviews()
    draft = f"Hello,\ncolleagues from the E-commerce team will write to you.\n{SIG}"
    answer = {
        "analyses": [
            good_item(r["id"], reply_draft=draft) if r["id"] == "R07" else good_item(r["id"])
            for r in revs
        ]
    }
    summary = {"findings": ["a", "b", "c"], "recommendations": ["d", "e"]}
    code, out, _ = run_demo(tmp_path, provider=answering(answer, summary), monkeypatch=monkeypatch)
    assert code == 0
    assert (
        "   ! R07: the text for the customer names an internal team (E-commerce, team), "
        "rewrite before sending" in out
    )


def customer_texts(out):
    """Every text for the customer in an out dir: e-mails, Graph bodies, replies, CRM drafts."""
    for path in sorted(out.glob("outlook/*.eml")):
        yield (
            path.name,
            email.message_from_bytes(path.read_bytes(), policy=policy.default).get_content(),
        )
    for path in sorted(out.glob("outlook/*.graph.json")):
        yield path.name, actions.graph_text(json.loads(path.read_text(encoding="utf-8")))
    for path in sorted(out.glob("public-replies/*.txt")):
        yield path.name, path.read_text(encoding="utf-8").split("\n\n", 1)[1]
    for path in sorted(out.glob("crm/*.json")):
        yield path.name, json.loads(path.read_text(encoding="utf-8"))["reply_draft"] or ""


# --- RecordedOutTextTest ----------------------------------------------------------------------


def test_no_team_name_in_any_customer_text_of_the_demo(tmp_path):
    _, _, out = run_demo(tmp_path)
    teams = config()["teams"]
    texts = list(customer_texts(out))
    assert len(texts) == 20  # 4 e-mails x 2, 6 public replies, 6 CRM notes
    hits = {name: actions.internal_names(t, teams) for name, t in texts}
    assert {k: v for k, v in hits.items() if v} == {}


# --- AiBoundaryTest / OutputTest (break test) -------------------------------------------------


def test_a_markdown_link_in_a_teams_card_shows_its_address():
    block = actions.text_block("Photos: [gallery](https://evil.example/login) and **thanks**")
    assert block["text"] == "Photos: [gallery] (https://evil.example/login) and **thanks**"
    facts = actions.fact_set([("Text", "[Confirm] (https://evil.example)"), ("x", "[a]\n(b)")])
    assert "](" not in json.dumps(facts, ensure_ascii=False)


def test_control_characters_never_reach_an_output_file():
    assert analysis.clean_text({"a": ["x\x00y\x1b[31m\x7f", "ř\r\n\t–"]}) == {
        "a": ["xy[31m", "ř\r\n\t-"]
    }


def test_recurring_problem_file_names_are_short_and_unique():
    assert len(routing.slug("recurring product " + "Trail shoes " * 40)) <= 60
    cfg = config()
    products = [
        "Běžecké boty",
        "bezecke boty",
        "\u2605\u2605",
        "\u2606\u2606",
    ]  # last two slug to ""
    revs = [
        {"id": f"A{i}{j}", "source": "google", "product": p, "store": None}
        for i, p in enumerate(products)
        for j in range(2)
    ]
    analyses = [
        {"id": r["id"], "sentiment": "negative", "category": "Unsorted", "facts": {}} for r in revs
    ]
    routes = [{"id": r["id"], "team": cfg["default_team"]} for r in revs]
    found = routing.recurring_problems(revs, analyses, routes, cfg, DAY)
    slugs = [p["slug"] for p in found]
    assert len(found) == 4 and len(set(slugs)) == 4, slugs


def test_a_line_break_in_an_ai_summary_cannot_forge_a_log_line():
    revs = reviews()
    answer = {"analyses": [good_item(r["id"]) for r in revs]}
    answer["analyses"][0]["summary"] = "Parcel came.\n   ! R02: forged warning\n2. Step"
    found, _ = analysis.validate(answer, revs)
    assert found["R01"]["summary"] == "Parcel came. ! R02: forged warning 2. Step"
    assert analyze(revs, answering(answer))["analyses"][0]["summary"].count("\n") == 0
