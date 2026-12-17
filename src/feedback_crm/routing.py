"""Step 3 routing: deterministic business rules from config/routing.json.

The model classifies, these rules decide: category -> team, store categories -> the store of the
review, urgency -> SLA in working days (weekends and the listed public holidays skipped). A due
date the model proposes can only bring the SLA date forward; a date in the past is replaced by the
SLA date and flagged. The business edits the JSON, not the prompt.

A review whose text matches an instruction-like phrase of the config is flagged
`possible_injection` and always gets a task, whatever the model says. It is a phrase list, not a
defence against every injection: a steered category or urgency on a review it misses still moves
the owner or the SLA.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG_FILE = ROOT / "config" / "routing.json"
URGENCIES = ["high", "medium", "low"]
TEAM_KEYS = ["asana_project", "assignee", "role", "teams_channel"]
UNSORTED = "Unsorted"
INJECTION_FLAG = "possible_injection"

SOURCE_LABELS = {
    "review_portal": "review portal",
    "google": "Google",
    "eshop_survey": "e-shop survey",
    "eshop_review": "e-shop review",
    "store_qr": "store QR code",
}
# Where the customer wrote, short form for the name of a recurring problem.
PLACE_LABELS = {
    "review_portal": "review portal",
    "google": "Google",
    "eshop_survey": "e-shop",
    "eshop_review": "e-shop",
    "store_qr": "store",
}
GROUP_KINDS = {
    "product": "the same product",
    "category": "the same category",
    "store": "the same store",
}


def load_config(path=CONFIG_FILE) -> dict:
    """Read and check the routing config. A config that cannot work -> ValueError, one reason."""
    try:
        cfg = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise ValueError(f"cannot read {path} ({exc.strerror or exc})") from None
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{path} is not valid JSON in UTF-8 ({exc})") from None
    if not isinstance(cfg, dict):
        raise ValueError("the config must be an object")
    for key, kind in (
        ("default_team", str),
        ("categories", dict),
        ("categories_with_amount", dict),
        ("store_categories", list),
        ("stores", dict),
        ("sla_working_days", dict),
        ("task_for_urgency", list),
        ("recurring_problems", dict),
        ("teams", dict),
    ):
        if not isinstance(cfg.get(key), kind):
            raise ValueError(f"key {key} is missing or has the wrong shape")
    for key in ("categories", "categories_with_amount", "stores"):
        for name, team in cfg[key].items():
            if not isinstance(team, str):
                raise ValueError(f"{key}.{name}: the value must be a team name")
    tags = cfg.get("asana_tags", {})
    if not isinstance(tags, dict) or any(not isinstance(gid, str) for gid in tags.values()):
        raise ValueError("asana_tags must be an object with tag ids as text")
    if not cfg["task_for_urgency"] or any(u not in URGENCIES for u in cfg["task_for_urgency"]):
        raise ValueError(f"task_for_urgency must be a non-empty list of: {', '.join(URGENCIES)}")
    max_rating = cfg.get("task_for_rating_at_most", 0)
    if isinstance(max_rating, bool) or not isinstance(max_rating, int) or not 0 <= max_rating <= 5:
        raise ValueError("task_for_rating_at_most must be a whole number from 0 to 5")
    for name, team in cfg["teams"].items():
        if not isinstance(team, dict) or any(not isinstance(team.get(k), str) for k in TEAM_KEYS):
            raise ValueError(f"team {name}: needs {', '.join(TEAM_KEYS)}")
    if cfg["default_team"] not in cfg["teams"]:
        raise ValueError(f"default team {cfg['default_team']} is not in teams")
    for urgency in URGENCIES:
        days = cfg["sla_working_days"].get(urgency)
        if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= 60:
            raise ValueError(f"sla_working_days.{urgency} must be a whole number from 1 to 60")
    repeat = cfg["recurring_problems"]
    if isinstance(repeat.get("min_count"), bool) or not isinstance(repeat.get("min_count"), int):
        raise ValueError("recurring_problems.min_count must be a whole number from 2")
    if repeat["min_count"] < 2:
        raise ValueError("recurring_problems.min_count must be a whole number from 2")
    if repeat.get("urgency") not in URGENCIES or not isinstance(
        repeat.get("team_for_product"), str
    ):
        raise ValueError("recurring_problems needs urgency and team_for_product")
    for key in ("injection_phrases", "injection_json_keys"):
        value = cfg.get(key, [])
        if not isinstance(value, list) or any(
            not isinstance(v, str) or not v.strip() for v in value
        ):
            raise ValueError(f"{key} must be a list of non-empty texts")
    holidays = cfg.get("holidays")
    try:
        if not isinstance(holidays, list) or any(
            not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) for d in holidays
        ):
            raise ValueError
        cfg["_holidays"] = {date.fromisoformat(d) for d in holidays}
    except (TypeError, ValueError):
        raise ValueError("holidays must be a list of YYYY-MM-DD dates") from None
    return cfg


def add_working_days(start: date, days: int, holidays=()) -> date:
    """The date `days` working days after `start`; Saturdays, Sundays and holidays do not count."""
    day = start
    while days > 0:
        day += timedelta(days=1)
        if day.weekday() < 5 and day not in holidays:
            days -= 1
    return day


def long_day(day: date) -> str:
    """'Monday 23 November 2026'"""
    return f"{day:%A} {day.day} {day:%B %Y}"


def fold(text: str) -> str:
    """Lower case without diacritics, so 'Označ' and 'oznac' are the same."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def injection_hits(text: str, cfg: dict) -> list[str]:
    """The config's instruction-like phrases found in a review text.

    A phrase matches its words in order with up to three other words between them, and its last
    word as a prefix ('vyřešen' matches 'vyřešenou'); a JSON key matches as `"key":`.
    """
    folded = fold(text)
    hits = []
    for phrase in cfg.get("injection_phrases", []):
        words = re.findall(r"\w+", fold(phrase))
        pattern = r"\b" + r"(?:\W+\w+){0,3}?\W+".join(map(re.escape, words))
        if words and re.search(pattern, folded):
            hits.append(phrase)
    for key in cfg.get("injection_json_keys", []):
        if re.search(r'"' + re.escape(fold(key)) + r'"\s*:', folded):
            hits.append(f'"{key}":')
    return hits


def deadline_words(days: int, after_message: bool = False) -> str:
    """What a reply draft promises for an SLA of `days` working days; words true on any day."""
    words = "by the next working day" if days == 1 else f"within {days} working days"
    return f"{words} after your message" if after_message else words


def _known_team(team, rule, cfg):
    """A team name the config does not define falls back to the default team, with a warning."""
    if team in cfg["teams"]:
        return team, rule, None
    default = cfg["default_team"]
    return (
        default,
        f"{rule}; team {team} missing in config -> {default}",
        f"team {team!r} not in teams",
    )


def team_for(review: dict, analysis: dict, cfg: dict):
    """(team, rule as text, warning or None) for one analysed review."""
    category = analysis["category"]
    default = cfg["default_team"]
    if category in cfg["store_categories"]:
        store, origin = review.get("store"), "from the review"
        if not store:
            store, origin = analysis["facts"].get("store"), "from the AI facts"
        if not store:
            return default, f"{category} without a known store -> {default}", None
        team = cfg["stores"].get(store)
        if not team:
            return (
                default,
                f"{category}, store {store} has no team in the config -> {default}",
                f"store {store!r} has no team in the config",
            )
        return _known_team(team, f"{category} -> store {origin} ({store})", cfg)
    team = cfg["categories_with_amount"].get(category)
    if team and analysis["facts"].get("amount"):
        return _known_team(team, f"{category} with an amount -> {team}", cfg)
    team = cfg["categories"].get(category)
    if not team:
        return (
            default,
            f"{category} has no team in the config -> {default}",
            f"category {category!r} has no team",
        )
    return _known_team(team, f"{category} -> {team}", cfg)


def due_for(analysis: dict, sla_due: date, today: date) -> tuple[date, str | None]:
    """The rule's SLA date, or the model's earlier due date when it is not in the past.

    A model date before today is never used (flagged); a date after the SLA date is ignored
    (flagged).
    """
    proposed = analysis.get("due_date")
    if proposed is None:
        return sla_due, None
    try:
        day = date.fromisoformat(proposed)
    except (TypeError, ValueError):
        return sla_due, f"model due date {proposed!r} is not a date, SLA date used"
    if day < today:
        return sla_due, f"model due date {proposed} is in the past, SLA date {sla_due} used"
    if day > sla_due:
        return sla_due, f"model due date {proposed} is after the SLA date, SLA date {sla_due} used"
    return day, None


def route(reviews, analyses, cfg: dict, today: date) -> list[dict]:
    """One route per analysis, in input order: team, role, urgency, SLA, due date and flags."""
    by_id = {r["id"]: r for r in reviews}
    routes = []
    max_rating = cfg.get("task_for_rating_at_most", 0)
    for a in analyses:
        review = by_id[a["id"]]
        team, rule, warning = team_for(review, a, cfg)
        days = cfg["sla_working_days"][a["urgency"]]
        due, due_flag = due_for(a, add_working_days(today, days, cfg["_holidays"]), today)
        flags = [f for f in (warning, due_flag) if f]
        if a["origin"] != "ai":
            flags.append(f"analysis from the {a['origin']}: {a.get('error', '')}".rstrip(": "))
        hits = injection_hits(review["text"], cfg)
        if hits:
            flags.append(f"{INJECTION_FLAG}: text matches {', '.join(map(repr, hits))}")
        task = (
            a["urgency"] in cfg["task_for_urgency"]
            # Unsorted always needs a person to sort it, whatever the urgency.
            or a["category"] == UNSORTED
            # A low rating always gets a task, whatever the model says (prompt injection guard).
            or review["rating"] <= max_rating
            # Instruction-like text always goes to a person, whatever the model says.
            or bool(hits)
        )
        routes.append(
            {
                "id": a["id"],
                "team": team,
                "role": cfg["teams"][team]["role"],
                "urgency": a["urgency"],
                "sla_days": days,
                "due": due.isoformat(),
                "task": task,
                "rule": rule,
                "warning": warning,
                "flags": flags,
            }
        )
    return routes


def slug(text: str, limit: int = 60) -> str:
    """A file name part: ASCII letters, digits and hyphens, at most `limit` characters."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")[:limit].rstrip("-")


def recurring_problems(reviews, analyses, routes, cfg: dict, today: date) -> list[dict]:
    """Negative reviews grouped by product, category and store; a group of >= min_count is a
    recurring problem. The review's own product / store fields come first, the AI facts second.
    A group with the same reviews as an earlier (more specific) group is not repeated."""
    repeat = cfg["recurring_problems"]
    by_id = {r["id"]: r for r in reviews}
    team_of = {t["id"]: t["team"] for t in routes}
    groups: dict = {}
    for a in analyses:
        if a["sentiment"] != "negative":
            continue
        r = by_id[a["id"]]
        keys = {
            "product": r.get("product") or a["facts"].get("product"),
            "category": a["category"] if a["category"] != UNSORTED else None,
            "store": r.get("store") or a["facts"].get("store"),
        }
        for kind, value in keys.items():
            if value:
                group = groups.setdefault(
                    (kind, value.strip().casefold()), {"key": value.strip(), "reviews": []}
                )
                group["reviews"].append(a["id"])

    found, seen = [], set()
    for kind in GROUP_KINDS:
        for (k, _), group in groups.items():
            members = group["reviews"]
            if k != kind or len(members) < repeat["min_count"] or tuple(members) in seen:
                continue
            seen.add(tuple(members))
            found.append(
                _problem(kind, group["key"], members, by_id, analyses, team_of, cfg, today)
            )
    # Two keys can give one file name ('Trail shoes' and 'trail-shoes', or names in another script).
    taken = {r["id"].casefold() for r in reviews}
    for problem in found:
        base, n = problem["slug"], 1
        while problem["slug"] in taken:
            n += 1
            problem["slug"] = f"{base}-{n}"
        taken.add(problem["slug"])
    return found


def _problem(kind, key, members, by_id, analyses, team_of, cfg, today):
    repeat = cfg["recurring_problems"]
    default = cfg["default_team"]
    categories = " + ".join(
        dict.fromkeys(
            a["category"] for a in analyses if a["id"] in members and a["category"] != UNSORTED
        )
    )
    if kind == "product":
        team, rule = repeat["team_for_product"], "recurring problem with a product"
        subject = f"{key}, {categories}" if categories else key
    elif kind == "store":
        team, rule = cfg["stores"].get(key), f"recurring problem at store {key}"
        subject = f"store {key}, {categories}" if categories else f"store {key}"
    else:
        member_teams = {team_of[m] for m in members}
        team = member_teams.pop() if len(member_teams) == 1 else default
        rule, subject = f"recurring problem in category {key}", key
    if team is None:
        team, warning = default, f"store {key!r} has no team in the config"
        rule = f"{rule}, store has no team in the config -> {default}"
    else:
        team, rule, warning = _known_team(team, f"{rule} -> {team}", cfg)
    places = " + ".join(dict.fromkeys(PLACE_LABELS[by_id[m]["source"]] for m in members))
    topic = f"{subject} ({len(members)}x, {places})"
    days = cfg["sla_working_days"][repeat["urgency"]]
    return {
        "slug": slug(f"recurring {kind} {key}"),
        "kind": kind,
        "key": key,
        "title": f"Recurring problem: {topic}",
        "topic": topic,
        "why": f"{len(members)} negative reviews with {GROUP_KINDS[kind]}",
        "reviews": members,
        "team": team,
        "role": cfg["teams"][team]["role"],
        "urgency": repeat["urgency"],
        "sla_days": days,
        "due": add_working_days(today, days, cfg["_holidays"]).isoformat(),
        "rule": rule,
        "warning": warning,
    }
