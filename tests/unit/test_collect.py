"""Step 1 collect: the data file, its checks and the prompt rows (ported from the source suite)."""

from __future__ import annotations

import argparse
import json
from datetime import date

import pytest
from conftest import DAY, raw_rows, reviews, run_cli, with_first, write_data

from feedback_crm import analysis, cli, demo


def run_rows(tmp_path, rows, day="2026-11-20"):
    path = write_data(tmp_path, rows)
    code, out = run_cli(
        ["demo", "--today", day, "--data", str(path), "--out", str(tmp_path / "out")]
    )
    return code, out


# --- CollectTest ------------------------------------------------------------------------------


def test_fifteen_reviews_in_one_format():
    revs = reviews()
    assert [r["id"] for r in revs] == [f"R{i:02d}" for i in range(1, 16)]
    keys = set(demo.REQUIRED + demo.OPTIONAL)
    for r in revs:
        assert set(r) == keys
        assert r["source"] in demo.SOURCES and r["channel"] in demo.CHANNELS
        if r["customer"]:
            assert r["customer"]["email"].endswith("@example.com")


def test_r02_names_a_deadline_after_the_run_day():
    r02 = reviews()[1]
    assert r02["date"] == "2026-11-19"
    assert "Příští sobotu běžím půlmaraton, výměnu potřebuju do pátku." in r02["text"]


def test_prompt_has_every_review_the_day_the_categories_and_no_email():
    cfg = cli.routing.load_config()
    prompt = analysis.build_prompt(reviews(), DAY, cfg["sla_working_days"], cfg["teams"])
    for r in reviews():
        assert f'"id": "{r["id"]}"' in prompt
    assert "@example.com" not in prompt
    assert "{{" not in prompt.split("## Reviews")[0]
    assert "Today is Friday 20 November 2026." in prompt
    assert ", ".join(analysis.CATEGORIES) in prompt


def test_prompt_contact_per_review():
    rows = {r["id"]: analysis.prompt_row(r) for r in reviews()}
    assert rows["R02"]["contact"] == "e-mail"
    assert rows["R04"]["contact"] == "public reply"
    assert rows["R06"]["contact"] == "none"
    assert rows["R12"]["contact"] == "none"


# --- BadDataTest ------------------------------------------------------------------------------


def test_bad_data_is_one_error_line_and_exit_2(tmp_path):
    rows = raw_rows()
    cases = [
        [dict(rows[0], rating="five")],
        ["nonsense"],
        {"reviews": rows},
        [dict(rows[0], id=1)],
        [dict(rows[0], customer="Ondrej")],
        [dict(rows[1], customer={"name": "Ondřej Kabelka", "email": "no at sign"})],
        "{ broken",
    ]
    for n, value in enumerate(cases):
        code, out = run_cli(
            [
                "demo",
                "--data",
                str(write_data(tmp_path, value, f"d{n}.json")),
                "--out",
                str(tmp_path / "o"),
            ]
        )
        assert code == 2, n
        errors = [line for line in out.splitlines() if "ERROR" in line]
        assert len(errors) == 1, out
        assert errors[0].startswith("ERROR in the data: ")
    code, out = run_cli(
        ["demo", "--data", str(tmp_path / "missing.json"), "--out", str(tmp_path / "o")]
    )
    assert code == 2 and "ERROR in the data: " in out
    assert not (tmp_path / "o").exists()


def test_data_with_bom_loads(tmp_path):
    path = tmp_path / "bom.json"
    path.write_text(json.dumps(raw_rows(), ensure_ascii=False), encoding="utf-8-sig")
    assert len(demo.load_reviews(path)) == 15


# --- IdTest (break test) ----------------------------------------------------------------------


def test_an_id_that_points_outside_out_is_refused_and_nothing_is_written(tmp_path):
    for n, bad in enumerate(
        ("../../ESCAPED", "/tmp/ESCAPED", "R01/../../ESCAPED", "a:b", "R01 ", "x" * 41, "R\x0001")
    ):
        case = tmp_path / f"c{n}"
        case.mkdir()
        code, out = run_rows(case, with_first(id=bad))
        assert code == 2, bad
        assert "ERROR in the data: item 1: id" in out, bad
        assert [p.name for p in case.iterdir()] == ["reviews.json"], bad


def test_windows_device_names_and_ids_that_differ_only_in_case_are_refused(tmp_path):
    for bad in ("CON", "nul", "Com1", "LPT9"):
        assert run_rows(tmp_path, with_first(id=bad))[0] == 2, bad
    code, out = run_rows(tmp_path, with_first(id=raw_rows()[1]["id"].lower()))
    assert code == 2 and "duplicate id" in out


# --- FieldTest (break test) -------------------------------------------------------------------


def test_rating_is_a_whole_number_1_to_5(tmp_path):
    for good, value in ((5, 5), (5.0, 5), ("5", 5), (" 4 ", 4), (1, 1)):
        assert demo.rating_value(good) == value
    for bad in (
        4.5,
        True,
        False,
        0,
        6,
        -1,
        "4.5",
        "five",
        "",
        None,
        float("inf"),
        float("nan"),
        [5],
    ):
        assert demo.rating_value(bad) is None, bad
    code, out = run_rows(tmp_path, with_first(rating=4.5))
    assert code == 2 and "rating must be a whole number 1-5, not 4.5" in out


def test_infinite_rating_and_deep_nesting_are_an_error_not_a_traceback(tmp_path):
    path = tmp_path / "d.json"
    for raw in ('[{"id": "R01", "rating": 1e999}]', "[" * 100000):
        path.write_text(raw, encoding="utf-8")
        with pytest.raises(ValueError):
            demo.load_reviews(path)


def test_text_fields_must_be_text(tmp_path):
    for field in (
        {"product": 123},
        {"store": ["Millpond"]},
        {"order": {"number": 1}},
        {"customer": {"name": 7, "email": "jan@example.com"}},
    ):
        code, out = run_rows(tmp_path, with_first(**field))
        assert code == 2, field
        assert "ERROR in the data: review R01:" in out, field


def test_line_breaks_and_control_characters_in_one_line_fields_are_removed(tmp_path):
    rows = with_first(
        product="Jacket\r\nBcc: x@evil.example", store="Millpond\x00", order="2026\n-1"
    )
    code, out = run_rows(tmp_path, rows)
    assert code == 0, out
    first = demo.load_reviews(write_data(tmp_path, rows))[0]
    assert (first["product"], first["store"], first["order"]) == (
        "Jacket Bcc: x@evil.example",
        "Millpond",
        "2026 -1",
    )


def test_duplicate_keys_lone_surrogates_and_odd_years_are_errors(tmp_path):
    path = tmp_path / "d.json"
    row = json.dumps(raw_rows()[0], ensure_ascii=False)[:-1]
    for raw in (f'[{row}, "text": "x"}}]', f'[{row}, "product": "\\ud800"}}]'):
        path.write_text(raw, encoding="utf-8")
        with pytest.raises(ValueError):
            demo.load_reviews(path)
    for day in ("0001-01-01", "1900-05-05", "9999-12-31"):
        assert run_rows(tmp_path, with_first(date=day))[0] == 2, day
    code, out = run_rows(tmp_path, with_first(date="2026-12-24"))
    assert code == 0
    assert "! date after the run day (2026-11-20): R01" in out


def test_a_line_break_in_the_customer_name_stays_out_of_the_mail_headers(tmp_path):
    rows = with_first()
    row = next(r for r in rows if (r.get("customer") or {}).get("email"))
    row["customer"]["name"] = "Jan Novotný\r\nBcc: x@evil.example"
    review = next(r for r in demo.load_reviews(write_data(tmp_path, rows)) if r["id"] == row["id"])
    assert review["customer"]["name"] == "Jan Novotný Bcc: x@evil.example"


# --- DayTest (break test) ---------------------------------------------------------------------


def test_today_far_outside_this_century_is_a_clear_error():
    for bad in ("9999-12-31", "0001-01-01", "20261120", "2026-W47-5"):
        with pytest.raises(argparse.ArgumentTypeError):
            cli.iso_day(bad)
    assert cli.iso_day("2026-11-20") == date(2026, 11, 20)


def test_a_year_without_holidays_in_the_config_is_named_in_the_run(tmp_path):
    code, out = run_rows(tmp_path, raw_rows(), day="2028-04-14")
    assert code == 0
    assert "   ! holidays in the config cover 2026-2027 only" in out
    assert "cover 2026-2027 only" not in run_rows(tmp_path, raw_rows())[1]


# --- DateDataTest -----------------------------------------------------------------------------


def test_bad_date_is_a_data_error(tmp_path):
    for n, bad in enumerate(["20. 11. 2026", "2026-02-30", "20261120", 20261120, None]):
        path = write_data(tmp_path, [dict(raw_rows()[0], date=bad)], f"d{n}.json")
        with pytest.raises(ValueError, match="date must be YYYY-MM-DD"):
            demo.load_reviews(path)
        code, out = run_cli(["demo", "--data", str(path), "--out", str(tmp_path / "o")])
        assert code == 2
        assert "ERROR in the data: review R01: date must be YYYY-MM-DD" in out
        assert "Traceback" not in out
