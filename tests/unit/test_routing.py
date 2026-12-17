"""Step 3 routing: rules, SLA, holidays, recurring problems, config checks (ported + due date)."""

from __future__ import annotations

import copy
import json
from datetime import date, timedelta

import pytest
from conftest import (
    DAY,
    analyze,
    answering,
    config,
    flow,
    good_answer,
    good_item,
    recorded,
    reviews,
    run_cli,
    tools,
)

from feedback_crm import analysis, routing


def by_id(routes):
    return {t["id"]: t for t in routes}


def easter_sunday(year):
    """Gregorian Easter Sunday (anonymous algorithm), to check the holiday list without memory."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 19 * l_) // 433
    month = (h + l_ - 7 * m + 90) // 25
    return date(year, month, (h + l_ - 7 * m + 33 * month + 19) % 32)


# --- RoutingTest ------------------------------------------------------------------------------


def test_rules_from_config():
    revs, analyses = recorded()
    routes = by_id(routing.route(revs, analyses, config(), DAY))
    expected = {
        "R01": "Logistics", "R02": "Customer care", "R03": "Warranty claims",
        "R04": "Store Riverside",
        "R05": "Warranty claims", "R07": "E-commerce", "R08": "Finance", "R09": "Store Millpond",
        "R10": "Purchasing", "R11": "E-commerce", "R12": "Store Riverside", "R14": "Customer care",
        "R15": "Warranty claims",
    }  # fmt: skip
    for rid, team in expected.items():
        assert routes[rid]["team"] == team, rid
    assert routes["R04"]["role"] == "store manager"
    assert routes["R04"]["warning"] is None and routes["R04"]["flags"] == []


def test_store_category_uses_the_ai_fact_when_the_review_has_no_store():
    revs, analyses = (copy.deepcopy(x) for x in recorded())
    revs[3]["store"] = None
    analyses[3]["facts"]["store"] = "Northgate"
    team, rule, _ = routing.team_for(revs[3], analyses[3], config())
    assert team == "Store Northgate" and "from the AI facts" in rule


def test_payment_without_amount_goes_to_ecommerce():
    revs, analyses = recorded()
    a = copy.deepcopy(analyses[7])
    assert routing.team_for(revs[7], a, config())[0] == "Finance"
    a["facts"]["amount"] = None
    assert routing.team_for(revs[7], a, config())[0] == "E-commerce"


def test_missing_team_or_category_falls_back_with_a_warning(tmp_path):
    revs, analyses = recorded()
    cfg = copy.deepcopy(config())
    del cfg["teams"]["Logistics"]
    del cfg["categories"]["Warranty claims"]
    routes = by_id(routing.route(revs, analyses, cfg, DAY))
    assert len(routes) == 15
    for rid in ("R01", "R13", "R03"):
        assert routes[rid]["team"] == "Customer care" and routes[rid]["warning"]
    assert "missing in config" in routes["R01"]["rule"]
    _, recurring, done = flow(revs, analyses, tmp_path, cfg)
    delivery = next(p for p in recurring if p["key"] == "Delivery")
    assert delivery["team"] == "Customer care"
    assert [c["id"] for c in done["cases"]] == [r["id"] for r in revs]


def test_unsorted_gets_an_internal_task_only(tmp_path):
    revs, analyses = (copy.deepcopy(x) for x in recorded())
    analyses[1] = analysis.fallback_analysis(
        revs[1], "missing from the answer"
    )  # R02, has an e-mail
    analyses[0] = analysis.fallback_analysis(
        revs[0], "missing from the answer"
    )  # R01, review portal
    routes, _, done = flow(revs, analyses, tmp_path)
    assert (routes[1]["team"], routes[1]["urgency"], routes[1]["task"]) == (
        "Customer care",
        "medium",
        True,
    )
    assert tools(done, "R02") == ["asana", "crm"]
    assert tools(done, "R01") == ["asana"]
    assert not (tmp_path / "outlook" / "R02.eml").exists()
    assert not (tmp_path / "public-replies" / "R01.txt").exists()
    task = json.loads((tmp_path / "asana" / "R02.json").read_text(encoding="utf-8"))["data"]
    assert revs[1]["text"] in task["notes"]
    assert "Reply draft: none, a person must sort the review first" in task["notes"]
    assert config()["asana_tags"]["manual triage"] in task["tags"]
    assert "Flag: analysis from the fallback: missing from the answer" in task["notes"]


def test_store_without_a_team_warns(tmp_path, monkeypatch):
    revs, analyses = recorded()
    cfg = copy.deepcopy(config())
    del cfg["stores"]["Millpond"], cfg["stores"]["Riverside"]
    routes = by_id(routing.route(revs, analyses, cfg, DAY))
    assert routes["R09"]["team"] == "Customer care"
    assert routes["R09"]["warning"] == "store 'Millpond' has no team in the config"
    assert "store Millpond has no team in the config" in routes["R09"]["rule"]
    assert routes["R14"]["warning"] is None  # praise without any store: no warning
    recurring = routing.recurring_problems(revs, analyses, list(routes.values()), cfg, DAY)
    riverside = next(p for p in recurring if p["kind"] == "store")
    assert (riverside["team"], riverside["warning"]) == (
        "Customer care",
        "store 'Riverside' has no team in the config",
    )
    monkeypatch.setattr(routing, "load_config", lambda path=None: cfg)
    _, out = run_cli(["demo", "--out", str(tmp_path / "o")])
    assert "! R09: store 'Millpond' has no team in the config" in out


def test_unsorted_always_makes_a_task(tmp_path):
    revs, analyses = (copy.deepcopy(x) for x in recorded())
    analyses[0].update(category="Unsorted", urgency="low", churn_risk=False)  # valid model answer
    routes, _, done = flow(revs, analyses, tmp_path)
    assert routes[0]["task"] and routes[0]["due"] == "2026-12-01"  # low SLA, 7 working days
    assert "asana" in tools(done, "R01")
    task = json.loads((tmp_path / "asana" / "R01.json").read_text(encoding="utf-8"))["data"]
    assert config()["asana_tags"]["manual triage"] in task["tags"]
    assert not routes[9]["task"]  # R10 Assortment low, 4 stars: still no task


def test_unsorted_with_low_urgency_and_four_stars_still_gets_a_task():
    revs, analyses = (copy.deepcopy(x) for x in recorded())
    r10 = analyses[9]
    assert (r10["id"], revs[9]["rating"]) == ("R10", 4)
    r10.update(category="Unsorted", urgency="low", churn_risk=False, legal_risk=False)
    route = routing.route(revs, analyses, config(), DAY)[9]
    assert (route["urgency"], route["task"]) == ("low", True)  # neither urgency nor rating


def test_draft_note_says_where_the_draft_is(tmp_path):
    revs, analyses = (copy.deepcopy(x) for x in recorded())
    analyses[5]["reply_draft"] = (
        f"Hello,\nwe check the zip.\n{analysis.SIGNATURE}"  # R06, no contact
    )
    analyses[9].update(urgency="medium", awaits_reply=False)  # R10: e-mail, positive -> CRM only
    flow(revs, analyses, tmp_path)
    r06 = json.loads((tmp_path / "asana" / "R06.json").read_text(encoding="utf-8"))["data"]["notes"]
    assert "Reply draft: nowhere to send it, the customer left no contact" in r06
    assert "CRM" not in r06
    assert not (tmp_path / "crm" / "R06.json").exists()
    r10 = json.loads((tmp_path / "asana" / "R10.json").read_text(encoding="utf-8"))["data"]["notes"]
    assert "Reply draft: in the CRM note, the customer expects no reply" in r10
    assert json.loads((tmp_path / "crm" / "R10.json").read_text(encoding="utf-8"))["reply_draft"]


def test_malformed_customer_email_is_a_data_error(tmp_path):
    rows = json.loads((routing.ROOT / "data" / "reviews.json").read_text(encoding="utf-8"))
    for bad in (
        "no at sign",
        "ondrej@",
        "ondrej@example",
        "a@b@example.com",
        "ondrej @example.com",
        7,
    ):
        data = copy.deepcopy(rows)
        data[1]["customer"]["email"] = bad
        path = tmp_path / "reviews.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        code, out = run_cli(["demo", "--data", str(path), "--out", str(tmp_path / "out")])
        assert code == 2
        assert f"ERROR in the data: review R02: invalid customer e-mail {bad!r}" in out
        assert not (tmp_path / "out").exists()


def test_guard_raises_urgency_before_routing(tmp_path):
    revs = reviews()[:2]
    answer = {
        "analyses": [
            good_item("R01", churn_risk=True, urgency="low"),
            good_item("R02", urgency="low"),
        ]
    }
    analyses, _ = analysis.finalize(answer, revs)
    routes, _, done = flow(revs, analyses, tmp_path)
    assert [(t["urgency"], t["sla_days"], t["due"]) for t in routes] == [
        ("high", 1, "2026-11-23"),
        ("low", 7, "2026-12-01"),
    ]
    assert "teams" in tools(done, "R01")
    assert (tmp_path / "asana" / "R01.json").exists()
    assert (
        tmp_path / "asana" / "R02.json"
    ).exists()  # 2 stars: the rating rule makes a task anyway


def test_bad_config_is_one_clear_error(tmp_path, monkeypatch):
    raw = json.loads(routing.CONFIG_FILE.read_text(encoding="utf-8"))
    cases = {
        "default_team": dict(raw, default_team="Legal department"),
        "sla": dict(raw, sla_working_days={"high": 1, "medium": 3}),
        "json": "{ broken",
    }
    for name, value in cases.items():
        path = tmp_path / f"{name}.json"
        path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")
        with pytest.raises(ValueError):
            routing.load_config(path)
    code, out = run_cli(
        ["demo", "--config", str(tmp_path / "json.json"), "--out", str(tmp_path / "out")]
    )
    assert code == 2 and "ERROR in the config: " in out
    assert not (tmp_path / "out").exists()


# --- SlaTest ----------------------------------------------------------------------------------


def test_working_days_skip_weekends_and_holidays():
    add = routing.add_working_days
    assert add(date(2026, 11, 20), 1) == date(2026, 11, 23)  # Fri -> Mon
    assert add(date(2026, 11, 20), 3) == date(2026, 11, 25)
    assert add(date(2026, 11, 20), 7) == date(2026, 12, 1)
    assert add(date(2026, 11, 21), 1) == date(2026, 11, 23)  # Sat -> Mon
    assert add(date(2026, 11, 22), 1) == date(2026, 11, 23)  # Sun -> Mon
    assert add(date(2026, 11, 19), 1) == date(2026, 11, 20)
    assert add(date(2026, 12, 23), 1, config()["_holidays"]) == date(2026, 12, 28)


def test_due_dates_follow_the_run_day():
    revs, analyses = recorded()
    for today, high, mid in (
        (DAY, "2026-11-23", "2026-11-25"),
        (date(2026, 11, 23), "2026-11-24", "2026-11-26"),
    ):
        routes = routing.route(revs, analyses, config(), today)
        assert {t["due"] for t in routes if t["urgency"] == "high"} == {high}
        assert {t["due"] for t in routes if t["urgency"] == "medium"} == {mid}


def test_holidays_are_the_czech_public_holidays_of_2026_and_2027():
    holidays = config()["_holidays"]
    assert routing.add_working_days(date(2026, 11, 16), 1, holidays) == date(2026, 11, 18)
    fixed = [
        (1, 1),
        (5, 1),
        (5, 8),
        (7, 5),
        (7, 6),
        (9, 28),
        (10, 28),
        (11, 17),
        (12, 24),
        (12, 25),
        (12, 26),
    ]
    for year in (2026, 2027):
        easter = easter_sunday(year)
        expected = {date(year, m, d) for m, d in fixed} | {
            easter - timedelta(days=2),
            easter + timedelta(days=1),
        }
        assert {d for d in holidays if d.year == year} == expected, year


def test_prompt_deadline_words_come_from_the_config_sla():
    def words(days):
        return "by the next working day" if days == 1 else f"within {days} working days"

    revs, cfg = reviews(), config()
    shipped = cfg["sla_working_days"]
    for sla in (shipped, dict(shipped, high=2, medium=5)):
        prompt = analysis.build_prompt(revs, DAY, sla, cfg["teams"])
        assert "{{" not in prompt.split("## Reviews")[0]
        for urgency in ("high", "medium"):
            assert f'{urgency} = "{words(sla[urgency])}"' in prompt
            assert f'{urgency} = "{words(sla[urgency])} after your message"' in prompt
        assert "low without a deadline" in prompt
    assert "by the next working day" not in analysis.build_prompt(
        revs, DAY, dict(shipped, high=2), cfg["teams"]
    )


def test_cache_warns_when_the_sla_changed_since_the_recording(tmp_path):
    revs = reviews()
    cache = tmp_path / "analysis.json"
    analyze(revs, answering(good_answer(revs)), cache_path=cache, record=True)
    same = analyze(revs, answering("x"), cache_path=cache)
    assert [p for p in same["problems"] if "SLA" in p] == []
    cfg = config()
    edited = analysis.analyze(
        revs, answering("x"), DAY, dict(cfg["sla_working_days"], high=2), cfg["teams"], cache
    )
    assert (
        "the cached drafts promise the SLA of the recording, not of the config"
        in edited["problems"]
    )
    assert edited["from_cache"] == 15


def test_cache_warns_when_the_run_day_differs_from_the_recording_day(tmp_path):
    revs = reviews()
    cache = tmp_path / "analysis.json"
    analyze(revs, answering(good_answer(revs)), cache_path=cache, record=True)
    same_day = analyze(revs, answering("x"), cache_path=cache)["problems"]
    assert [p for p in same_day if "recording day" in p] == []
    later = analyze(revs, answering("x"), cache_path=cache, today=date(2026, 11, 23))
    assert later["problems"][-1] == (
        "the cached drafts count deadlines from the recording day (2026-11-20), "
        "this run from 2026-11-23: check the dates in them"
    )
    assert later["from_cache"] == 15


def test_long_date_names_the_weekday_for_every_day():
    monday = date(2026, 11, 23)
    names = [analysis.long_date(monday + timedelta(days=i)).split()[0] for i in range(7)]
    assert names == ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    assert analysis.long_date(date(2026, 11, 21)) == "Saturday 21 November 2026"
    assert routing.long_day(date(2026, 11, 21)) == "Saturday 21 November 2026"


# --- model due date (bad sample 2 is in test_bad_samples.py) ----------------------------------


def test_an_earlier_model_due_date_not_in_the_past_is_used():
    sla_due = date(2026, 11, 25)
    assert routing.due_for({"due_date": "2026-11-23"}, sla_due, DAY) == (date(2026, 11, 23), None)
    assert routing.due_for({"due_date": "2026-11-20"}, sla_due, DAY) == (DAY, None)
    assert routing.due_for({"due_date": None}, sla_due, DAY) == (sla_due, None)
    day, flag = routing.due_for({"due_date": "2026-12-31"}, sla_due, DAY)
    assert day == sla_due and "after the SLA date" in flag


# --- RecurringTest ----------------------------------------------------------------------------


def groups(revs, analyses):
    routes = routing.route(revs, analyses, config(), DAY)
    return [p["reviews"] for p in routing.recurring_problems(revs, analyses, routes, config(), DAY)]


def test_review_fields_first_ai_facts_second():
    revs, analyses = (copy.deepcopy(x) for x in recorded())
    analyses[4]["facts"]["product"] = "jacket"  # R05: the review's own product wins
    analyses[3]["facts"]["product"] = (
        "bunda Larch Winter"  # R04 has no product field: the fact counts
    )
    assert ["R04", "R05", "R06"] in groups(revs, analyses)


def test_only_negatives_and_no_duplicate_groups():
    revs, analyses = (copy.deepcopy(x) for x in recorded())
    analyses[12]["sentiment"] = "neutral"  # R13
    found = groups(revs, analyses)
    assert found == [["R05", "R06"], ["R05", "R06", "R15"], ["R04", "R12"]]
    assert len(found) == len({tuple(g) for g in found})


def test_unsorted_is_not_a_category_group():
    revs = reviews()
    analyses = [analysis.fallback_analysis(r, "x") for r in revs]
    routes = routing.route(revs, analyses, config(), DAY)
    found = routing.recurring_problems(revs, analyses, routes, config(), DAY)
    assert found
    assert [p for p in found if p["kind"] == "category"] == []
    assert not any("Unsorted" in p["title"] for p in found)


# --- ConfigValuesTest (break test) ------------------------------------------------------------


def test_wrong_config_values_are_refused(tmp_path):
    good = json.loads(routing.CONFIG_FILE.read_text(encoding="utf-8"))
    cases = {
        "unknown urgency for tasks": ("task_for_urgency", ["urgent"]),
        "no urgency for tasks": ("task_for_urgency", []),
        "team as a list": ("categories", {**good["categories"], "Delivery": ["Logistics"]}),
        "team as an object": (
            "categories_with_amount",
            {"E-shop and payments": {"team": "Finance"}},
        ),
        "store team as a list": ("stores", {**good["stores"], "Riverside": ["Store Riverside"]}),
        "tags as a list": ("asana_tags", ["9001"]),
        "tag id as a number": ("asana_tags", {"high": 9001}),
        "huge SLA": ("sla_working_days", {**good["sla_working_days"], "low": 10**9}),
        "compact holiday": ("holidays", ["20261117"]),
        "no holidays key": ("holidays", None),
        "rating rule out of range": ("task_for_rating_at_most", 9),
    }
    for label, (key, value) in cases.items():
        cfg = {k: v for k, v in good.items() if k != key}
        if value is not None:
            cfg[key] = value
        path = tmp_path / "routing.json"
        path.write_text(json.dumps(cfg), encoding="utf-8")
        with pytest.raises(ValueError):
            routing.load_config(path)
        assert label
