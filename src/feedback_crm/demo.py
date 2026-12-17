"""The five steps in one run: collect, analyse, route, act, summarise.

`python -m feedback_crm demo` runs offline with the fake provider on the fictional sample data and
prints where the output went. Exit 0 = done, 1 = a provider stop (live-call cap, failed record),
2 = bad input (data, config, an out dir that cannot be written).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from collections import Counter
from contextlib import redirect_stdout
from datetime import date, timedelta
from email.errors import HeaderParseError
from email.headerregistry import Address
from pathlib import Path

from . import actions, analysis, report, routing
from .providers import BudgetExceeded, ProviderError

ROOT = Path(__file__).resolve().parents[2]
DATA_FILE = ROOT / "data" / "reviews.json"
FAKE_ANSWERS = ROOT / "data" / "fake-analysis.json"
DEMO_DAY = date(2026, 11, 20)  # the sample data is from November 2026

SOURCES = list(routing.SOURCE_LABELS)
CHANNELS = ["online", "offline"]
REQUIRED = ["id", "source", "channel", "date", "rating", "text"]
OPTIONAL = ["customer", "order", "store", "product"]
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
# The id names the output files (asana/R01.json, outlook/R01.eml): a safe file name everywhere.
REVIEW_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
DEVICE_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(10)),
    *(f"LPT{i}" for i in range(10)),
}
FIRST_DAY, LAST_DAY = date(2000, 1, 1), date(2099, 12, 31)


def valid_email(text) -> bool:
    """A plain address 'name@example.com' that the e-mail module accepts as an addr-spec."""
    if not isinstance(text, str) or not EMAIL.fullmatch(text):
        return False
    try:
        Address(addr_spec=text)
    except (ValueError, HeaderParseError):
        return False
    return True


def valid_day(text) -> bool:
    """A calendar day written YYYY-MM-DD."""
    if not isinstance(text, str) or not ISO_DAY.fullmatch(text):
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def unique_keys(pairs):
    keys = [key for key, _ in pairs]
    twice = next((key for key in keys if keys.count(key) > 1), None)
    if twice is not None:
        raise ValueError(f"key {twice!r} appears twice in one item")
    return dict(pairs)


def one_line(value):
    """Names, products, stores and order numbers go into mail headers and file lines: one line."""
    if isinstance(value, str):
        return " ".join(analysis.CONTROL_CHARS.sub("", value).split())
    return value


def rating_value(value):
    """Stars as a whole number 1-5: 5, 5.0 and "5" are accepted, 4.5, true, 0 or 6 are not."""
    if isinstance(value, str) and re.fullmatch(r"[1-5]", value.strip()):
        return int(value)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 5:
        return value
    return None


def load_reviews(path=DATA_FILE) -> list[dict]:
    """Step 1 collect: all feedback in one format, whatever the channel. Bad data -> ValueError."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys)
    except OSError as exc:
        raise ValueError(f"cannot read {path} ({exc.strerror or exc})") from None
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{path} is not valid JSON in UTF-8 ({exc})") from None
    if not isinstance(raw, list) or not raw:
        raise ValueError("the file must hold a non-empty list of reviews")
    reviews, seen = [], set()
    for n, row in enumerate(raw, 1):
        if not isinstance(row, dict):
            raise ValueError(f"item {n} is not an object")
        missing = [k for k in REQUIRED if k not in row]
        if missing:
            raise ValueError(f"review {row.get('id', n)}: missing {', '.join(missing)}")
        rid = row["id"]
        if not isinstance(rid, str) or not REVIEW_ID.fullmatch(rid) or rid.upper() in DEVICE_NAMES:
            raise ValueError(
                f"item {n}: id {rid!r} cannot be used as a file name "
                "(at most 40 characters: ASCII letters, digits, - and _)"
            )
        if rid.casefold() in seen:
            raise ValueError(f"review {rid}: duplicate id (case does not count)")
        if row["source"] not in SOURCES or row["channel"] not in CHANNELS:
            raise ValueError(f"review {rid}: unknown source or channel")
        rating = rating_value(row["rating"])
        if rating is None:
            raise ValueError(
                f"review {rid}: rating must be a whole number 1-5, not {row['rating']!r}"
            )
        if (
            not valid_day(row["date"])
            or not FIRST_DAY <= date.fromisoformat(row["date"]) <= LAST_DAY
        ):
            raise ValueError(
                f"review {rid}: date must be YYYY-MM-DD between {FIRST_DAY} and {LAST_DAY}, "
                f"not {row['date']!r}"
            )
        if not isinstance(row["text"], str):
            raise ValueError(f"review {rid}: text must be text")
        for key in ("product", "store"):
            if row.get(key) is not None and not isinstance(row[key], str):
                raise ValueError(f"review {rid}: {key} must be text, not {row[key]!r}")
        order = row.get("order")
        if order is not None and (isinstance(order, bool) or not isinstance(order, str | int)):
            raise ValueError(f"review {rid}: order must be text or a number, not {order!r}")
        customer = row.get("customer")
        if customer is not None and not isinstance(customer, dict):
            raise ValueError(f"review {rid}: customer must be an object")
        if customer and customer.get("email") is not None and not valid_email(customer["email"]):
            raise ValueError(f"review {rid}: invalid customer e-mail {customer['email']!r}")
        if customer and customer.get("name") is not None and not isinstance(customer["name"], str):
            raise ValueError(f"review {rid}: customer name must be text, not {customer['name']!r}")
        try:
            json.dumps(row, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError(
                f"review {rid}: holds a character that UTF-8 cannot write (lone surrogate)"
            ) from None
        seen.add(rid.casefold())
        review = {k: row[k] for k in REQUIRED}
        review["rating"] = rating
        review.update({k: one_line(row.get(k)) for k in OPTIONAL if k != "customer"})
        if isinstance(review["order"], int):
            review["order"] = str(review["order"])
        review["customer"] = (
            {**customer, "name": one_line(customer.get("name"))} if customer else customer
        )
        reviews.append(review)
    return reviews


def counts(values, order=None) -> str:
    c = Counter(values)
    keys = order or sorted(c)
    return ", ".join(f"{k} {c[k]}" for k in keys if c[k])


def short_day(iso: str) -> str:
    day = date.fromisoformat(iso)
    return f"{day.day} {day:%b}"


class Tee:
    """Writes to the real stdout and keeps a copy: the run log for run-log.txt and the page."""

    def __init__(self, stream):
        self.stream, self.parts = stream, []

    def write(self, text):
        self.parts.append(text)
        return self.stream.write(text)

    def flush(self):
        self.stream.flush()

    def text(self):
        return "".join(self.parts)


def shown_command(argv) -> str:
    """The command of this run without the out dir (the page must not depend on where it is)."""
    shown, skip = [], False
    for arg in argv:
        if skip:
            skip = False
            continue
        if arg == "--out":
            skip = True
            continue
        if not arg.startswith("--out="):
            shown.append(arg)
    return shlex.join(["python", "-m", "feedback_crm", "demo", *shown])


def run(options, provider, argv, tee) -> int:
    """Steps 1-5 into options.out. Everything printed here is the run log."""
    out = Path(options.out)
    today = options.today
    print("Brdovka Sport: customer reviews to actions (fictional data)")
    print()
    try:
        reviews = load_reviews(options.data)
    except ValueError as exc:
        print(f"ERROR in the data: {exc}")
        return 2
    try:
        cfg = routing.load_config(options.config)
    except ValueError as exc:
        print(f"ERROR in the config: {exc}")
        return 2
    print(f"1. Collect: {len(reviews)} reviews")
    later = [r["id"] for r in reviews if date.fromisoformat(r["date"]) > today]
    if later:
        print(f"   ! date after the run day ({today.isoformat()}): {', '.join(later)}")
    print(f"   channel: {counts([r['channel'] for r in reviews], CHANNELS)}")
    print(f"   source: {', '.join(f'{k} {v}' for k, v in report.source_groups(reviews).items())}")
    print()

    print("2. Analyse: one model call for the whole batch")
    result = analysis.analyze(
        reviews,
        provider,
        today,
        cfg["sla_working_days"],
        cfg["teams"],
        options.cache,
        options.record,
    )
    analyses = result["analyses"]
    print(f"   provider: {result['source']}")
    print(
        f"   by AI {result['analysed']}/{len(analyses)}, from cache {result['from_cache']}, "
        f"rule-based {result['fallback']}, Unsorted {result['unsorted']}"
    )
    for problem in result["problems"]:
        print(f"   ! {problem}")
    print(f"   sentiment: {counts([a['sentiment'] for a in analyses], analysis.SENTIMENTS)}")
    print(f"   urgency: {counts([a['urgency'] for a in analyses], analysis.URGENCIES)}")
    raised = [a["id"] for a in analyses if "urgency_model" in a]
    if raised:
        print(f"   rule risk -> high: {', '.join(raised)}")
    print()
    by_id = {r["id"]: r for r in reviews}
    for a in analyses:
        r = by_id[a["id"]]
        risks = ", ".join(actions.risk_words(a))
        risk = f"  {risks}" if risks else ""
        print(
            f"   {a['id']}  {r['source']:<13} {r['rating']}/5  {a['sentiment']:<8} "
            f"{a['urgency']:<6} {a['category']}{risk}"
        )
        print(f"        {a['summary']}")
    print()

    routes = routing.route(reviews, analyses, cfg, today)
    print(
        "3. Route: rules from config/routing.json, working days, "
        f"today is {routing.long_day(today)}"
    )
    years = sorted({d.year for d in cfg["_holidays"]})
    if years and not {today.year, (today + timedelta(days=31)).year} <= set(years):
        print(
            f"   ! holidays in the config cover {years[0]}-{years[-1]} only, "
            "other days skip weekends only"
        )
    for team in cfg["teams"]:
        mine = [t for t in routes if t["team"] == team]
        if mine:
            items = [
                f"{t['id']} {t['urgency']} "
                + (f"due {short_day(t['due'])}" if t["task"] else "no task")
                for t in mine
            ]
            print(f"   {team:<16} {', '.join(items)}")
    for t in routes:
        for flag in t["flags"]:
            print(f"   ! {t['id']}: {flag}")
    print()

    recurring = routing.recurring_problems(reviews, analyses, routes, cfg, today)
    done = actions.write_actions(out, reviews, analyses, routes, recurring, cfg, today)
    made = [(c, a["tool"]) for c in done["cases"] for a in c["actions"]]
    tally = Counter(tool for _, tool in made)
    urgent_cards = sum(1 for c, tool in made if tool == "teams" and c["urgency"] == "high")
    print("4. Act: simulated integrations, nothing is sent, files in the out dir")
    print(f"   Asana: tasks for reviews {tally['asana']}, for recurring problems {len(recurring)}")
    print(
        f"   Teams: urgent cases {urgent_cards}, praise {tally['teams'] - urgent_cards}, "
        f"recurring problems {len(recurring)}"
    )
    print(f"   Outlook: e-mail drafts {tally['outlook']}, a person sends them after checking")
    print(f"   public replies: proposals for public review sites {tally['public_reply']}")
    print(f"   CRM: notes on contacts {tally['crm']}")
    print(f"   no task: {', '.join(t['id'] for t in routes if not t['task']) or 'none'}")
    for p in done["recurring_problems"]:
        print(f"   {p['title']}: {', '.join(p['reviews'])} -> {p['team']}")
    for p in recurring:
        if p["warning"]:
            print(f"   ! {p['title']}: {p['warning']} -> {p['team']}")
    for warning in done["warnings"]:
        print(f"   ! {warning}")
    print()

    numbers = report.summary_numbers(reviews, analyses, routes, recurring, cfg["default_team"])
    print("5. Summarise for management: management-summary.md")
    print(
        f"   numbers from code: reviews {numbers['reviews']}, negative {numbers['negative']} "
        f"({numbers['negative_pct']}%), average {numbers['average_rating']} of 5, "
        f"urgent {numbers['urgency']['high']}"
    )
    summary = analysis.summarize(report.summary_payload(numbers), provider, options.record)
    report.write_summary(out, numbers, summary["text"], summary["source"])
    print(f"   AI part: {summary['source']}")
    print("   page: report.html, run log: run-log.txt")
    print()
    print("Done, nothing was sent.")
    report.write_page(
        out, reviews, analyses, done, numbers, cfg, result, summary, tee.text(), shown_command(argv)
    )
    if options.record:
        return 0 if result["saved"] and summary["valid"] else 1
    return 0


def main(options, provider, argv) -> int:
    """Run with the stdout copied into the run log; prints the out dir after the page is written."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if sys.stdout is None:  # started with stdout closed: the files are still written
        sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    tee = Tee(sys.stdout)
    with redirect_stdout(tee):
        try:
            code = run(options, provider, argv, tee)
        except BudgetExceeded as exc:
            print(f"STOP: {exc}, no call was made")
            return 1
        except ProviderError as exc:
            print(f"STOP: the record run needs a working provider ({exc}), nothing was saved")
            return 1
        except OSError as exc:
            print(
                f"ERROR: cannot write {exc.filename or ''} ({exc.strerror or exc}), "
                "run not finished"
            )
            return 2
    if code == 0:
        print(f"output written to {Path(options.out).resolve()}")
    return code
