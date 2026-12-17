"""Step 4 actions: simulated integrations. Every file in the out dir is the request body the real
tool would get.

Nothing is sent from here (no network code): the Outlook messages are drafts and the public
replies are proposals, a person checks and sends them. actions.json lists what was made for whom.
Files an earlier run wrote and this run did not are reported, never removed.
"""

from __future__ import annotations

import html
import json
import re
from datetime import UTC, date, datetime, time
from email import policy
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path

from .analysis import SIGNATURE, UNSORTED, clean_text
from .routing import SOURCE_LABELS, long_day

SENDER = Address("Customer care, Brdovka Sport", addr_spec="care@brdovka.example")
FIXED_TIME = time(9, 0)  # the .eml Date (UTC) on the run day, so the out dir is byte-reproducible
EML_POLICY = policy.SMTP.clone(max_line_length=76)  # CRLF; 76 = quoted-printable line limit
PUBLIC_SOURCES = ["google", "review_portal"]
TEAMS_LIMIT = 28 * 1024  # bytes, message size limit of a Teams webhook
CARD_SCHEMA = "http://adaptivecards.io/schemas/adaptive-card.json"
MAX_TEXT = 1000  # characters of one card text; review texts can be long
MAX_MEMBERS = 10  # reviews listed on one recurring-problem card
NEXT_STEP = "Next step (AI proposal, routing decides the team)"
UNIT_WORDS = r"(?i:(?<!\w)(?:team|department)s?(?!\w))"
HOLD_NOTE = "the reply draft names an internal team, rewrite before sending"


def short(text: str, limit: int) -> str:
    """Cut a text at a word boundary."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(",.;:") + "..."


def short_date(iso: str) -> str:
    day = date.fromisoformat(iso)
    return f"{day.day} {day:%b %Y}"


def source_line(review: dict) -> str:
    """'review portal, 1 star, 13 Nov 2026, store Millpond, order BS-50731, product'"""
    stars = f"{review['rating']} star{'s' if review['rating'] != 1 else ''}"
    parts = [SOURCE_LABELS[review["source"]], stars, short_date(review["date"])]
    if review.get("store"):
        parts.append(f"store {review['store']}")
    if review.get("order"):
        parts.append(f"order {review['order']}")
    if review.get("product"):
        parts.append(review["product"])
    return ", ".join(parts)


def working_days(n: int) -> str:
    return f"{n} working day{'s' if n != 1 else ''}"


def risk_words(analysis: dict) -> list[str]:
    pairs = (("churn risk", analysis["churn_risk"]), ("legal risk", analysis["legal_risk"]))
    return [w for w, flag in pairs if flag]


def internal_names(text: str, teams) -> list[str]:
    """What a text for the customer must not say: 'team' / 'department' and the team names of
    the config. The signature line is the company, not a team; a store as a place ('at our
    Millpond store') is not the team name 'Store Millpond'."""
    names = "|".join(re.escape(t) for t in sorted(teams, key=len, reverse=True))
    pattern = re.compile(UNIT_WORDS + (rf"|(?<!\w)(?:{names})(?!\w)" if names else ""))
    return [
        m.group(0)
        for line in text.splitlines()
        if line.strip() != SIGNATURE
        for m in pattern.finditer(line)
    ]


def graph_text(message: dict) -> str:
    """The visible text of a Graph draft body: one line per paragraph or <br>."""
    content = re.sub(r"<br>|</p>", "\n", message["body"]["content"])
    return html.unescape(re.sub(r"<[^>]+>", "", content))


def hold_draft(analysis: dict, hits) -> str:
    """A draft that names an internal team is held for a person: a note in urgency_reason, which
    the Asana task and the Teams card show."""
    analysis["urgency_reason"] = f"{analysis['urgency_reason'].rstrip()} ({HOLD_NOTE})"
    names = ", ".join(dict.fromkeys(hits))
    return (
        f"{analysis['id']}: the text for the customer names an internal team ({names}), "
        "rewrite before sending"
    )


# --- payloads in the documented shapes --------------------------------------------------------


def asana_task(name, notes, team, due_on, tags, also_in=()) -> dict:
    """Body of POST https://app.asana.com/api/1.0/tasks (assignee and tags are ids).

    `also_in` = more project ids: an Asana task can sit in several projects."""
    return {
        "data": {
            "name": name,
            "notes": notes,
            "projects": [team["asana_project"], *also_in],
            "assignee": team["assignee"],
            "due_on": due_on,
            "tags": tags,
        }
    }


def no_links(text: str) -> str:
    """Teams renders Markdown in cards: '[text](address)' from a customer would hide the address."""
    return re.sub(r"\]\s*\(", "] (", text)


def text_block(text: str, **style) -> dict:
    return {"type": "TextBlock", "text": no_links(short(text, MAX_TEXT)), "wrap": True, **style}


def fact_set(pairs) -> dict:
    facts = [{"title": t, "value": no_links(short(v, MAX_TEXT))} for t, v in pairs]
    return {"type": "FactSet", "facts": facts}


def teams_message(body) -> dict:
    """Body of a POST to a Teams Workflows webhook: one Adaptive Card."""
    return {
        "type": "message",
        "attachments": [
            {
                "contentType": "application/vnd.microsoft.card.adaptive",
                "contentUrl": None,
                "content": {
                    "$schema": CARD_SCHEMA,
                    "type": "AdaptiveCard",
                    "version": "1.4",
                    "body": body,
                },
            }
        ],
    }


def mail_text(draft: str) -> str:
    """The draft laid out as a person writes a mail: greeting, blank line, paragraphs, blank line,
    signature. Lines the model put apart are joined into one paragraph; a blank line keeps two."""
    lines = [line.strip() for line in draft.strip().splitlines()]
    head = [lines.pop(0)] if lines and lines[0].startswith("Hello") else []
    tail = [lines.pop()] if lines and lines[-1] == SIGNATURE else []
    paragraphs, current = [], []
    for line in [*lines, ""]:
        if line:
            current.append(line)
        elif current:
            paragraphs.append(" ".join(current))
            current = []
    return "\n\n".join(head + paragraphs + tail) + "\n"


def graph_message(subject: str, text: str, address: str, high: bool) -> dict:
    """Body of POST https://graph.microsoft.com/v1.0/me/messages: creates a draft, sends nothing."""
    blocks = [b for b in text.strip().split("\n\n") if b.strip()]
    content = "".join(
        "<p>" + "<br>".join(html.escape(line) for line in b.splitlines()) + "</p>" for b in blocks
    )
    return {
        "subject": subject,
        "importance": "high" if high else "normal",
        "body": {"contentType": "HTML", "content": content},
        "toRecipients": [{"emailAddress": {"address": address}}],
    }


def eml_draft(subject: str, text: str, customer: dict, today: date) -> bytes:
    """RFC 5322 message, UTF-8, marked unsent: a mail client opens it as a draft to check and send.
    Quoted-printable keeps every body line under the 998-octet limit, however long a paragraph is.
    """
    msg = EmailMessage(policy=EML_POLICY)
    msg["From"] = SENDER
    msg["To"] = Address(customer.get("name") or "", addr_spec=customer["email"])
    msg["Subject"] = subject
    msg["Date"] = format_datetime(datetime.combine(today, FIXED_TIME, tzinfo=UTC))
    msg["X-Unsent"] = "1"
    msg.set_content(text, cte="quoted-printable")
    return msg.as_bytes()


def reply_subject(review: dict) -> str:
    if review.get("order"):
        return f"Your review of order {review['order']}"
    if review.get("product"):
        return f"Your review: {review['product']}"
    return "Your review"


# --- per review -------------------------------------------------------------------------------


def task_name(review: dict, analysis: dict) -> str:
    """'R03 Warranty claims: ski boots, store Millpond'; never cut. Without product and store: the
    order, then the source."""
    product = review.get("product") or analysis["facts"].get("product")
    store = review.get("store") or analysis["facts"].get("store")
    order = review.get("order") or analysis["facts"].get("order")
    what = [p for p in (product, f"store {store}" if store else None) if p] or [
        f"order {order}" if order else SOURCE_LABELS[review["source"]]
    ]
    return f"{analysis['id']} {analysis['category']}: {', '.join(what)}"


def task_tags(analysis: dict, cfg: dict, recurring_member: bool) -> list[str]:
    words = [analysis["urgency"], *risk_words(analysis)]
    if recurring_member:
        words.append("recurring problem")
    if analysis["category"] == UNSORTED:
        words.append("manual triage")
    ids = cfg.get("asana_tags") or {}
    return [ids[w] for w in words if w in ids]


def task_notes(review, analysis, route, reply_file, default_team) -> str:
    customer = review.get("customer") or {}
    draft = analysis["reply_draft"].strip()
    lines = [
        f"Review {review['id']}: {source_line(review)}",
        f'"{review["text"]}"',
        "",
        f"Summary (AI): {analysis['summary']}",
        f"Urgency {analysis['urgency']}: {analysis['urgency_reason']}",
    ]
    if risk_words(analysis):
        lines.append(f"Risks: {', '.join(risk_words(analysis))}")
    lines.append(f"{NEXT_STEP}: {analysis['next_step']}")
    if customer.get("email"):
        lines.append(f"Customer: {customer.get('name') or 'no name'}, {customer['email']}")
    if reply_file and route["team"] != default_team:
        # The drafts are signed by customer care, so customer care sends them.
        lines.append(f"Reply to the customer: {default_team} checks and sends {reply_file}")
    elif reply_file:
        lines.append(f"Reply to the customer: check and send {reply_file}")
    elif draft and customer.get("email"):
        lines.append("Reply draft: in the CRM note, the customer expects no reply")
    elif draft:
        lines.append("Reply draft: nowhere to send it, the customer left no contact")
    elif analysis["category"] == UNSORTED:
        lines.append("Reply draft: none, a person must sort the review first")
    elif customer.get("email") or review["source"] in PUBLIC_SOURCES:
        lines.append("Reply draft: none")
    else:
        lines.append("Reply draft: none, the customer left no contact")
    for flag in route["flags"]:
        lines.append(f"Flag: {flag}")
    lines += [
        "",
        f"Routing: {route['rule']}, due in {working_days(route['sla_days'])} (config/routing.json)",
    ]
    return "\n".join(lines)


def urgent_card(review, analysis, route, task) -> dict:
    facts = [
        ("Review", f"{review['id']}, {source_line(review)}"),
        ("Why urgent", analysis["urgency_reason"]),
    ]
    if risk_words(analysis):
        facts.append(("Risks", ", ".join(risk_words(analysis))))
    facts += [
        ("Owner", f"{route['team']} ({route['role']})"),
        ("Due", long_day(date.fromisoformat(route["due"]))),
    ]
    if task:
        facts.append(("Asana task", task))
    return teams_message(
        [
            text_block(
                f"Urgent case {review['id']}: {analysis['category']}",
                weight="Bolder",
                size="Medium",
            ),
            text_block(analysis["summary"]),
            fact_set(facts),
            text_block(f"{NEXT_STEP}: {analysis['next_step']}"),
        ]
    )


def praise_card(review, analysis, route) -> dict:
    return teams_message(
        [
            text_block(
                f"Praise for {route['team']} ({review['id']})", weight="Bolder", size="Medium"
            ),
            text_block(f'"{review["text"]}"'),
            fact_set(
                [
                    ("Review", source_line(review)),
                    ("Next step (AI proposal)", analysis["next_step"]),
                ]
            ),
        ]
    )


def crm_note(review, analysis, route, task, reply_file, recurring_member) -> dict:
    """Generic CRM activity for a known contact; the CRM product is unknown, so no vendor shape."""
    tags = []
    if analysis["sentiment"] == "negative":
        tags.append("unhappy customer")
    elif analysis["sentiment"] == "positive":
        tags.append("happy customer")
    tags += risk_words(analysis)
    if analysis["awaits_reply"]:
        tags.append("awaits reply")
    if recurring_member:
        tags.append("recurring problem")
    customer = review["customer"]
    return {
        "contact": {"name": customer.get("name"), "email": customer["email"]},
        "type": "feedback",
        "source": SOURCE_LABELS[review["source"]],
        "date": review["date"],
        "rating": review["rating"],
        "order": review.get("order"),
        "text": review["text"],
        "tags": tags,
        "sentiment": analysis["sentiment"],
        "category": analysis["category"],
        "urgency": analysis["urgency"],
        "summary": analysis["summary"],
        "team": route["team"],
        "asana_task": task,
        "due": route["due"] if task else None,
        "next_step": analysis["next_step"],
        "reply_file": reply_file,
        "reply_draft": analysis["reply_draft"] or None,
    }


def public_reply(review: dict, text: str) -> str:
    head = (
        "Proposed public reply below the review, a person posts it after checking\n"
        f"Review {review['id']}: {source_line(review)}\n\n"
    )
    return head + mail_text(text)


# --- recurring problems -----------------------------------------------------------------------


def recurring_notes(problem, by_analysis, task_names) -> str:
    lines = [f"{problem['why']} in one run:", ""]
    for rid in problem["reviews"]:
        line = f"- {rid}: {by_analysis[rid]['summary']}"
        if task_names.get(rid):
            line += f" (Asana task {rid})"
        lines.append(line)
    lines += [
        "",
        "Find the common cause and propose a measure; the single cases have their own tasks.",
        f"Routing: {problem['rule']}, due in {working_days(problem['sla_days'])} "
        "(config/routing.json)",
    ]
    return "\n".join(lines)


def recurring_card(problem, by_analysis, task) -> dict:
    members = [(rid, by_analysis[rid]["summary"]) for rid in problem["reviews"][:MAX_MEMBERS]]
    rest = len(problem["reviews"]) - len(members)
    body = [
        text_block(problem["title"], weight="Bolder", size="Medium"),
        text_block(f"{problem['why']}."),
        fact_set(members),
    ]
    if rest > 0:
        body.append(text_block(f"and {rest} more"))
    body.append(
        fact_set(
            [
                ("Owner", f"{problem['team']} ({problem['role']})"),
                ("Due", long_day(date.fromisoformat(problem["due"]))),
                ("Asana task", task),
            ]
        )
    )
    return teams_message(body)


# --- writing ----------------------------------------------------------------------------------


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(clean_text(data), ensure_ascii=False, indent=2) + "\n"
    path.write_text(text, encoding="utf-8")


def write_teams(out, name, message, channel, warnings) -> dict:
    size = len(json.dumps(message, ensure_ascii=False).encode("utf-8"))
    if size > TEAMS_LIMIT:
        warnings.append(f"Teams message {name} has {size} B, over the limit of {TEAMS_LIMIT} B")
    write_json(out / "teams" / f"{name}.json", message)
    return {"tool": "teams", "channel": channel, "file": f"teams/{name}.json"}


def own_files(out: Path, record: dict) -> set[Path]:
    """The files a run listed in its actions.json, as paths inside `out`; others are ignored."""
    root = out.resolve()
    names = {
        action.get(key)
        for group in ("cases", "recurring_problems")
        for case in record.get(group) or []
        for action in case.get("actions") or []
        for key in ("file", "graph")
    }
    paths = ((out / name).resolve() for name in names if isinstance(name, str))
    return {path for path in paths if root in path.parents}


def previous_files(out: Path) -> set[Path]:
    try:
        return own_files(out, json.loads((out / "actions.json").read_text(encoding="utf-8")))
    except (OSError, ValueError, RecursionError, AttributeError, TypeError):
        return set()


def write_actions(out, reviews, analyses, routes, recurring, cfg, today) -> dict:
    """Write every simulated request into `out` and return what was made (also out/actions.json)."""
    out = Path(out)
    earlier = previous_files(out)
    by_id = {r["id"]: r for r in reviews}
    by_analysis = {a["id"]: a for a in analyses}
    members = {rid for p in recurring for rid in p["reviews"]}
    store_teams = set(cfg["stores"].values())
    default = cfg["default_team"]
    cases, task_names, warnings = [], {}, []

    for a, route in zip(analyses, routes, strict=True):
        r = by_id[a["id"]]
        rid, team = r["id"], cfg["teams"][route["team"]]
        customer = r.get("customer") or {}
        draft = a["reply_draft"].strip()
        made = []

        # Every text the customer would read: the draft (also in the CRM note) and the bodies below.
        customer_texts, reply_file = [draft], None
        if customer.get("email") and draft and (a["sentiment"] == "negative" or a["awaits_reply"]):
            subject = clean_text(reply_subject(r))
            text = mail_text(clean_text(draft))
            graph = graph_message(subject, text, customer["email"], a["urgency"] == "high")
            customer_texts += [text, graph_text(graph)]
            reply_file = f"outlook/{rid}.eml"
            made.append(
                {"tool": "outlook", "file": reply_file, "graph": f"outlook/{rid}.graph.json"}
            )
        elif r["source"] in PUBLIC_SOURCES and draft:
            reply = clean_text(public_reply(r, draft))
            customer_texts.append(reply)
            reply_file = f"public-replies/{rid}.txt"
            made.append({"tool": "public_reply", "file": reply_file})
        hits = [h for t in customer_texts for h in internal_names(t, cfg["teams"])]
        if hits:
            warnings.append(hold_draft(a, hits))
        if reply_file and reply_file.startswith("outlook/"):
            path = out / reply_file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(eml_draft(subject, text, customer, today))
            write_json(out / "outlook" / f"{rid}.graph.json", graph)
        elif reply_file:
            path = out / reply_file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(reply, encoding="utf-8")

        task = None
        if route["task"]:
            task = task_name(r, a)
            task_names[rid] = task
            also_in = (
                [cfg["teams"][default]["asana_project"]]
                if reply_file and route["team"] != default
                else []
            )
            body = asana_task(
                task,
                task_notes(r, a, route, reply_file, default),
                team,
                route["due"],
                task_tags(a, cfg, rid in members),
                also_in,
            )
            write_json(out / "asana" / f"{rid}.json", body)
            made.insert(0, {"tool": "asana", "file": f"asana/{rid}.json"})

        if a["urgency"] == "high":
            made.append(
                write_teams(
                    out, rid, urgent_card(r, a, route, task), team["teams_channel"], warnings
                )
            )
        elif a["category"] == "Praise" and route["team"] in store_teams:
            made.append(
                write_teams(out, rid, praise_card(r, a, route), team["teams_channel"], warnings)
            )

        if customer.get("email"):
            write_json(
                out / "crm" / f"{rid}.json", crm_note(r, a, route, task, reply_file, rid in members)
            )
            made.append({"tool": "crm", "file": f"crm/{rid}.json"})

        cases.append(
            {
                "id": rid,
                "team": route["team"],
                "role": route["role"],
                "urgency": route["urgency"],
                "due": route["due"],
                "rule": route["rule"],
                "flags": route["flags"],
                "actions": made,
            }
        )

    problems = []
    for p in recurring:
        team = cfg["teams"][p["team"]]
        name = p["slug"]
        tags = task_tags(
            {"urgency": p["urgency"], "churn_risk": False, "legal_risk": False, "category": ""},
            cfg,
            True,
        )
        notes = recurring_notes(p, by_analysis, task_names)
        write_json(
            out / "asana" / f"{name}.json", asana_task(p["title"], notes, team, p["due"], tags)
        )
        card = recurring_card(p, by_analysis, p["title"])
        made = [
            {"tool": "asana", "file": f"asana/{name}.json"},
            write_teams(out, name, card, team["teams_channel"], warnings),
        ]
        keys = ("title", "kind", "key", "reviews", "team", "role", "urgency", "due", "rule")
        problems.append({k: p[k] for k in keys} | {"actions": made})

    record = {"today": today.isoformat(), "cases": cases, "recurring_problems": problems}
    write_json(out / "actions.json", record)
    stale = sorted(path for path in earlier - own_files(out, record) if path.is_file())
    if stale:
        warnings.append(
            f"files of an earlier run in this folder that this run did not write: {len(stale)} "
            "(left in place)"
        )
    return {**record, "warnings": warnings}
