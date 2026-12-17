"""Step 5 summary for management: every number is computed here in code; the model writes only
three findings and two or three recommendations on top of these numbers (second call).

Writes management-summary.md and the one-page overview report.html (+ run-log.txt, the stdout of
the run). The page look is templates/report.html + templates/report.css; this code fills in data.
The page holds no absolute path and no clock time, so two runs of one input give the same bytes.
"""

from __future__ import annotations

import html
import json
import re
from collections import Counter
from datetime import date
from pathlib import Path

from . import actions
from .analysis import CATEGORIES, SENTIMENTS, UNSORTED, URGENCIES, clean_text
from .routing import PLACE_LABELS, SOURCE_LABELS, long_day

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "templates"
CHANNELS = ["online", "offline"]
SNIPPET = 100  # characters of the review text in the table
ACT_LABELS = {
    "asana": "task",
    "teams": "Teams",
    "outlook": "e-mail",
    "public_reply": "reply",
    "crm": "CRM",
}


def percent(part: int, whole: int) -> int:
    """Whole percent, rounded half up."""
    return (200 * part + whole) // (2 * whole) if whole else 0


def plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def period(first: str, last: str) -> str:
    a, b = date.fromisoformat(first), date.fromisoformat(last)
    if a.year != b.year:
        return f"{a.day} {a:%b %Y} - {b.day} {b:%b %Y}"
    if a.month != b.month:
        return f"{a.day} {a:%b} - {b.day} {b:%b %Y}"
    return f"{a.day}-{b.day} {b:%B %Y}"


def source_groups(reviews) -> dict:
    """Reviews per source group (review portal, Google, e-shop, store): one grouping everywhere."""
    groups = Counter(PLACE_LABELS[r["source"]] for r in reviews)
    return {g: groups[g] for g in dict.fromkeys(PLACE_LABELS.values()) if groups[g]}


def summary_numbers(reviews, analyses, routes, recurring, default_team: str) -> dict:
    by_id = {r["id"]: r for r in reviews}
    route_of = {t["id"]: t for t in routes}
    n = len(reviews)
    sentiments = Counter(a["sentiment"] for a in analyses)
    categories = Counter(a["category"] for a in analyses)
    negative = Counter(a["category"] for a in analyses if a["sentiment"] == "negative")
    dates = sorted(r["date"] for r in reviews)
    return {
        "period": {"from": dates[0], "to": dates[-1]},
        "reviews": n,
        "channels": {c: sum(r["channel"] == c for r in reviews) for c in CHANNELS},
        "sources": source_groups(reviews),
        "sentiment": {s: sentiments[s] for s in SENTIMENTS},
        "negative": sentiments["negative"],
        "negative_pct": percent(sentiments["negative"], n),
        "average_rating": f"{sum(r['rating'] for r in reviews) / n:.1f}",
        "categories": [
            {"category": c, "reviews": categories[c], "negative": negative[c]}
            for c in sorted(categories, key=lambda c: (-categories[c], CATEGORIES.index(c)))
        ],
        "urgency": {u: sum(a["urgency"] == u for a in analyses) for u in URGENCIES},
        "churn_risk": sum(a["churn_risk"] for a in analyses),
        "legal_risk": sum(a["legal_risk"] for a in analyses),
        "tasks": sum(t["task"] for t in routes),
        "flagged": sum(bool(t["flags"]) for t in routes),
        "default_team": default_team,
        "recurring_problems": [
            {"topic": p["topic"], "reviews": p["reviews"], "team": p["team"], "due": p["due"]}
            for p in recurring
        ],
        "urgent": [
            {
                "id": a["id"],
                "category": a["category"],
                "summary": a["summary"],
                "team": route_of[a["id"]]["team"],
                "due": route_of[a["id"]]["due"],
            }
            for a in analyses
            if a["urgency"] == "high"
        ],
        "no_task": [
            {"id": a["id"], "category": a["category"], "summary": a["summary"]}
            for a in analyses
            if not route_of[a["id"]]["task"]
        ],
        "review_list": [
            {
                "id": a["id"],
                "source": SOURCE_LABELS[by_id[a["id"]]["source"]],
                "rating": by_id[a["id"]]["rating"],
                "sentiment": a["sentiment"],
                "category": a["category"],
                "urgency": a["urgency"],
                "risks": actions.risk_words(a),
                "team": route_of[a["id"]]["team"],
                "summary": a["summary"],
            }
            for a in analyses
        ],
    }


def summary_payload(numbers: dict) -> dict:
    """What the model gets: the numbers and one-line summaries, without due dates (they depend on
    the run day)."""
    payload = {k: v for k, v in numbers.items() if k not in ("no_task", "flagged")}
    payload["recurring_problems"] = [
        {k: v for k, v in p.items() if k != "due"} for p in numbers["recurring_problems"]
    ]
    payload["urgent"] = [{k: v for k, v in c.items() if k != "due"} for c in numbers["urgent"]]
    return payload


def _day(iso: str) -> str:
    return long_day(date.fromisoformat(iso))


def _counts(mapping: dict) -> str:
    return ", ".join(f"{k} {v}" for k, v in mapping.items() if v)


def summary_markdown(numbers: dict, ai_text: dict | None, ai_missing: str | None = None) -> str:
    nb = numbers
    span = period(nb["period"]["from"], nb["period"]["to"])
    head = f"# Customer feedback {span}: management summary"
    lines = [head, ""]
    if ai_text:
        lines += ["## Main findings (AI proposal)", ""]
        lines += [f"{i}. {t}" for i, t in enumerate(ai_text["findings"], 1)]
        lines += ["", "## Recommendations (AI proposal)", ""]
        lines += [f"- {t}" for t in ai_text["recommendations"]]
    else:
        lines += ["## Main findings and recommendations", ""]
        lines += [f"No AI part: {ai_missing}. The numbers below were computed by code."]
    s = nb["sentiment"]
    lines += [
        "",
        "## Numbers",
        "",
        f"- Reviews: {nb['reviews']} ({_counts(nb['channels'])})",
        f"- Sources: {_counts(nb['sources'])}",
        f"- Negative: {nb['negative']} ({nb['negative_pct']}%), neutral {s['neutral']}, "
        f"positive {s['positive']}",
        f"- Average rating: {nb['average_rating']} of 5",
        f"- Urgency: {_counts(nb['urgency'])}",
        f"- Churn risk: {nb['churn_risk']}, legal risk: {nb['legal_risk']}",
        f"- Asana tasks: for reviews {nb['tasks']}, "
        f"for recurring problems {len(nb['recurring_problems'])}",
        f"- Cases with a flag (fallback, rejected model value, config warning): {nb['flagged']}",
        "",
        "## Categories",
        "",
        "| Category | Reviews | Of them negative |",
        "|---|---:|---:|",
    ]
    lines += [f"| {c['category']} | {c['reviews']} | {c['negative']} |" for c in nb["categories"]]
    lines += ["", "## Recurring problems", ""]
    lines += [
        f"- {p['topic']}: {', '.join(p['reviews'])}, owner {p['team']}, due {_day(p['due'])}"
        for p in nb["recurring_problems"]
    ] or ["- none"]
    lines += [
        "",
        "## Urgent cases",
        "",
        "| Review | What happened | Owner | Due |",
        "|---|---|---|---|",
    ]
    lines += [
        f"| {c['id']} {c['category']} | {c['summary'].replace('|', '/')} | {c['team']} "
        f"| {_day(c['due'])} |"
        for c in nb["urgent"]
    ]
    lines += ["", "## No task (low urgency)", ""]
    lines += [f"- {c['id']} {c['category']}: {c['summary']}" for c in nb["no_task"]] or ["- none"]
    return clean_text("\n".join(lines) + "\n")


def write_summary(out, numbers, ai_text, ai_missing=None) -> Path:
    path = Path(out) / "management-summary.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(summary_markdown(numbers, ai_text, ai_missing), encoding="utf-8")
    return path


# --- the page report.html ---------------------------------------------------------------------


def text(value) -> str:
    """Plain text -> escaped HTML."""
    return html.escape(str(value), quote=False)


def attr(value) -> str:
    return html.escape(str(value), quote=True)


def page_log(stdout: str) -> list[str]:
    """The run log for the page: steps 1-2, one line for steps 3-4 (their '!' lines stay), step 5
    to the end."""
    lines = stdout.rstrip("\n").split("\n")
    start = next((i for i, line in enumerate(lines) if line.startswith("3. ")), None)
    end = next((i for i, line in enumerate(lines) if line.startswith("5. ")), None)
    if start is None or end is None or end < start:
        return lines
    cut = lines[start:end]
    while cut and not cut[-1]:
        cut.pop()
    marker = f"... ({plural(len(cut), 'line')}, full log in run-log.txt)"
    warnings = [line for line in cut if line.lstrip().startswith("! ")]
    return [*lines[:start], marker, *warnings, "", *lines[end:]]


def terminal(command: str, stdout: str) -> str:
    lines = [f'<span class="t-cmd">$ {text(command)}</span>']
    for line in page_log(stdout):
        esc = text(line)
        if re.match(r"\d\. ", line):
            esc = f'<span class="t-step">{esc}</span>'
        elif line.lstrip().startswith("! "):
            esc = f'<span class="t-warn">{esc}</span>'
        elif line.startswith("Done"):
            esc = f'<span class="t-ok">{esc}</span>'
        lines.append(esc)
    return "\n".join(lines)


def flow(numbers, result, cases, recurring, ai_text) -> str:
    n = numbers["reviews"]
    made = Counter(a["tool"] for c in cases for a in c["actions"])
    tasks = made["asana"] + len(recurring)
    messages = made["teams"] + len(recurring)
    teams = len({c["team"] for c in cases})
    analysed = f"{result['analysed']}/{n} by AI"
    if result["from_cache"]:
        analysed += f", {result['from_cache']} from cache"
    if result["fallback"]:
        analysed += f", {result['fallback']} rule-based"
    steps = [
        ("Collect", f"{plural(n, 'review')} from {plural(len(numbers['sources']), 'source')}"),
        ("Analyse", analysed),
        ("Route", plural(teams, "team")),
        (
            "Act",
            f"{plural(tasks, 'task')}, {plural(messages, 'message')}, "
            f"{plural(made['outlook'], 'e-mail draft')}",
        ),
        (
            "Summarise",
            f"{plural(len(ai_text['findings']), 'finding')}, "
            f"{plural(len(ai_text['recommendations']), 'recommendation')}"
            if ai_text
            else "numbers from code, no AI part",
        ),
    ]
    return "\n".join(
        f'    <li class="flow-step"><span class="flow-n">{i}</span><b>{text(name)}</b>'
        f'<span class="flow-val">{text(val)}</span></li>'
        for i, (name, val) in enumerate(steps, 1)
    )


def row(review, analysis, case, focus: bool) -> str:
    place = f"{review['store']}, " if review.get("store") else ""
    acts = ", ".join(dict.fromkeys(ACT_LABELS[a["tool"]] for a in case["actions"])) or "none"
    flags = "; ".join(case["flags"])
    tools = " ".join(a["tool"] for a in case["actions"])
    return (
        f'      <tr class="rv-row"{" data-focus" if focus else ""}>\n'
        f'        <td class="c-id">{text(review["id"])}</td>\n'
        f"        <td>{text(SOURCE_LABELS[review['source']])}<br>"
        f"<small>{text(place + actions.short_date(review['date']))}</small></td>\n"
        f'        <td class="c-num">{review["rating"]}/5</td>\n'
        f'        <td lang="cs">{text(actions.short(review["text"], SNIPPET))}</td>\n'
        f'        <td data-sent="{attr(analysis["sentiment"])}">'
        f"{text(analysis['sentiment'])}</td>\n"
        f"        <td>{text(analysis['category'])}</td>\n"
        f'        <td data-urg="{attr(analysis["urgency"])}">{text(analysis["urgency"])}</td>\n'
        f"        <td>{text(case['team'])}<br>"
        f"<small>due {text(actions.short_date(case['due']))}</small></td>\n"
        f'        <td data-acts="{attr(tools)}">{text(acts)}</td>\n'
        f'        <td class="c-flag">{text(flags) if flags else "-"}</td>\n'
        "      </tr>"
    )


def pick_detail(analyses, cases) -> str:
    """The case shown end to end: urgent, with task, Teams card and e-mail draft; a risk first."""
    tools = {c["id"]: {a["tool"] for a in c["actions"]} for c in cases}

    def rank(i):
        a = analyses[i]
        full = {"asana", "teams", "outlook"} <= tools[a["id"]]
        return (not full, a["urgency"] != "high", not (a["legal_risk"] or a["churn_risk"]), i)

    return analyses[min(range(len(analyses)), key=rank)]["id"]


def fields(pairs) -> str:
    return "\n".join(f"        <dt>{text(k)}</dt><dd>{v}</dd>" for k, v in pairs)


def sim(kind: str, label: str, body: list[str], foot: str) -> str:
    return "\n".join(
        [
            f'    <article class="card sim" data-kind="{kind}">',
            f'      <header class="sim-head">{text(label)} '
            '<span class="badge">simulated</span></header>',
            *body,
            f'      <p class="sim-foot">{text(foot)}</p>',
            "    </article>",
        ]
    )


def asana_sim(task, cfg, task_file) -> str:
    data = task["data"]
    team_of = {t["asana_project"]: name for name, t in cfg["teams"].items()}
    owner = team_of.get(data["projects"][0], "?")
    keep = ("Risks:", "Reply to the customer:", "Reply draft:", "Flag:", "Routing:")
    checks = [line for line in data["notes"].split("\n") if line.startswith(keep)]
    return sim(
        "asana",
        "Asana task",
        [
            f"      <h3>{text(data['name'])}</h3>",
            '      <dl class="kv">',
            fields(
                [
                    ("Owner", text(owner)),
                    ("Due", text(_day(data["due_on"]))),
                    ("Projects", text(", ".join(team_of.get(g, g) for g in data["projects"]))),
                ]
            ),
            "      </dl>",
            f"      <p>{'<br>'.join(text(line) for line in checks)}</p>",
        ],
        f"Shortened, full task in {task_file}",
    )


def teams_sim(message, channel, message_file) -> str:
    body = message["attachments"][0]["content"]["body"]
    blocks = [b["text"] for b in body if b["type"] == "TextBlock"]
    facts = [
        (f["title"], text(f["value"]))
        for b in body
        if b["type"] == "FactSet"
        for f in b["facts"]
        if f["title"] not in ("Review", "Asana task")
    ]
    return sim(
        "teams",
        "Teams message",
        [
            f"      <p><small>Channel {text(channel)}</small></p>",
            f"      <h3>{text(blocks[0])}</h3>",
            f"      <p>{text(blocks[1])}</p>",
            '      <dl class="kv">',
            fields(facts),
            "      </dl>",
        ],
        f"Shortened, full message in {message_file}",
    )


def outlook_sim(graph, eml_file) -> str:
    paragraphs = re.findall(r"<p>(.*?)</p>", graph["body"]["content"], re.S)
    return sim(
        "outlook",
        "Outlook e-mail draft",
        [
            '      <dl class="kv">',
            fields(
                [
                    ("To", text(graph["toRecipients"][0]["emailAddress"]["address"])),
                    ("Subject", f"<b>{text(graph['subject'])}</b>"),
                ]
            ),
            "      </dl>",
            '      <div class="mail">',
            *[f"        <p>{p}</p>" for p in paragraphs],  # already escaped by graph_message
            "      </div>",
        ],
        f"Draft, not sent: {eml_file}",
    )


def detail(review, analysis, case, out, cfg) -> dict:
    files = {a["tool"]: a for a in case["actions"]}

    def read(name):
        return json.loads((Path(out) / name).read_text(encoding="utf-8"))

    sims = []
    if "asana" in files:
        sims.append(asana_sim(read(files["asana"]["file"]), cfg, files["asana"]["file"]))
    if "teams" in files:
        sims.append(
            teams_sim(
                read(files["teams"]["file"]), files["teams"]["channel"], files["teams"]["file"]
            )
        )
    if "outlook" in files:
        sims.append(outlook_sim(read(files["outlook"]["graph"]), files["outlook"]["file"]))
    customer = review.get("customer") or {}
    facts = [
        ("Sentiment", text(analysis["sentiment"])),
        ("Tone", text(analysis["tone"])),
        ("Category", text(analysis["category"])),
        ("Urgency", text(analysis["urgency"])),
        ("Why", text(analysis["urgency_reason"])),
        ("Churn risk", "yes (rule in code: urgency high)" if analysis["churn_risk"] else "no"),
        ("Legal risk", "yes (rule in code: urgency high)" if analysis["legal_risk"] else "no"),
        ("Routed to", text(f"{case['team']}: {case['rule']}")),
    ]
    return {
        "d_id": text(review["id"]),
        "d_title": text(actions.task_name(review, analysis)),
        "d_count": text(f"{len(sims)} of the {plural(len(case['actions']), 'prepared action')}"),
        "d_source": text(actions.source_line(review)),
        "d_quote": text(review["text"]),
        "d_author": text(customer.get("name") or "no name"),
        "d_summary": text(analysis["summary"]),
        "d_facts": fields(facts),
        "d_sims": "\n".join(sims),
    }


def kpi(label, value, note) -> str:
    return (
        f'    <div class="card kpi"><p class="kpi-label">{text(label)}</p>'
        f'<p class="kpi-value">{text(value)}</p><p class="kpi-note">{text(note)}</p></div>'
    )


def management(numbers, ai_text, ai_missing) -> dict:
    nb = numbers
    n, u = nb["reviews"], nb["urgency"]["high"]
    dues = sorted(c["due"] for c in nb["urgent"])
    kpis = [
        kpi("Reviews", n, " / ".join(f"{k} {v}" for k, v in nb["sources"].items())),
        kpi("Negative", f"{nb['negative_pct']}%", f"{nb['negative']} of {plural(n, 'review')}"),
        kpi(
            "Average rating",
            f"{nb['average_rating']} of 5",
            f"{nb['churn_risk']} churn risk, {nb['legal_risk']} legal risk",
        ),
        kpi("Urgent cases", u, f"first due {_day(dues[0])}" if dues else "nothing due"),
    ]
    bars = [
        f'        <li><span class="bar-name">{text(c["category"])}</span>'
        f'<span class="bar" style="--n:{c["reviews"]}; --neg:{c["negative"]}"></span>'
        f'<span class="bar-val">{c["reviews"]} ({c["negative"]} negative)</span></li>'
        for c in nb["categories"]
    ]
    reps = [
        f"        <li><b>{text(p['topic'])}</b><br><small>{text(', '.join(p['reviews']))}: "
        f"{text(p['team'])}, due {text(_day(p['due']))}</small></li>"
        for p in nb["recurring_problems"]
    ] or ["        <li>No recurring problem</li>"]
    urgs = [
        f"        <li><b>{text(c['id'])}</b> {text(c['summary'])}<br><small>{text(c['team'])}, "
        f"due {text(_day(c['due']))}</small></li>"
        for c in nb["urgent"]
    ] or ["        <li>No urgent case</li>"]
    if ai_text:
        notes = [f"        <li>{text(t)}</li>" for t in ai_text["findings"]]
        recs = [f"        <li>{text(t)}</li>" for t in ai_text["recommendations"]]
        lead, mark = (
            "Numbers computed by code; findings and recommendations proposed by the model.",
            " (AI proposal)",
        )
    else:
        notes = [f"        <li>{text(f'No AI part: {ai_missing}.')}</li>"]
        recs = ["        <li>No AI part.</li>"]
        lead, mark = "Numbers computed by code; the AI part is missing in this run.", ""
    return {
        "v_title": text(f"{plural(n, 'review')}, {plural(u, 'urgent case')}"),
        "v_lead": text(lead),
        "kpis": "\n".join(kpis),
        "bars_max": str(max((c["reviews"] for c in nb["categories"]), default=1)),
        "bars": "\n".join(bars),
        "reps": "\n".join(reps),
        "urgs": "\n".join(urgs),
        "notes_title": text(f"Main findings{mark}"),
        "recs_title": text(f"Recommendations{mark}"),
        "notes": "\n".join(notes),
        "recs": "\n".join(recs),
    }


def render_page(
    out, reviews, analyses, done, numbers, cfg, result, summary, stdout, command
) -> str:
    """Fill templates/report.html with the data of this run; the CSS goes inline (one file)."""
    cases = done["cases"]
    case_of = {c["id"]: c for c in cases}
    by_id = {r["id"]: r for r in reviews}
    order = {u: i for i, u in enumerate(URGENCIES)}
    focus = pick_detail(analyses, cases)
    analysis_of = {a["id"]: a for a in analyses}
    ranked = sorted(analyses, key=lambda a: order[a["urgency"]])
    s = numbers["sentiment"]
    values = {
        "run_model": text(result["model"] or "none, rule-based fallback"),
        "run_source": text(result["source"]),
        "run_problems": text(plural(len(result["problems"]), "problem")),
        "flow": flow(numbers, result, cases, done["recurring_problems"], summary["text"]),
        "terminal": terminal(command, stdout),
        "overview_title": text(
            f"{plural(numbers['reviews'], 'review')}, {numbers['flagged']} flagged"
        ),
        "m_neg": str(s["negative"]),
        "m_neu": str(s["neutral"]),
        "m_pos": str(s["positive"]),
        "unsorted": str(result["unsorted"]),
        "rows": "\n".join(
            row(by_id[a["id"]], a, case_of[a["id"]], a["id"] == focus) for a in ranked
        ),
        **detail(by_id[focus], analysis_of[focus], case_of[focus], out, cfg),
        **management(numbers, summary["text"], summary["source"]),
    }
    page = (TEMPLATES / "report.html").read_text(encoding="utf-8")
    left = sorted(set(re.findall(r"\{\{(\w+)\}\}", page)) - values.keys())
    if left:
        raise ValueError(f"the template has unfilled places: {', '.join(left)}")
    # One pass over the template: braces inside the data are never read as placeholders.
    page = re.sub(r"\{\{(\w+)\}\}", lambda m: values[m.group(1)], page)
    page = clean_text(page)
    page = re.sub(r"[ \t]*<!--.*?-->[ \t]*\n?", "", page, flags=re.S)
    css = (TEMPLATES / "report.css").read_text(encoding="utf-8")
    return page.replace('<link rel="stylesheet" href="report.css">', f"<style>\n{css}</style>")


def write_page(
    out, reviews, analyses, done, numbers, cfg, result, summary, stdout, command
) -> Path:
    """Write run-log.txt (the stdout of this run) and report.html."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "run-log.txt").write_text(stdout, encoding="utf-8")
    page = render_page(out, reviews, analyses, done, numbers, cfg, result, summary, stdout, command)
    path = out / "report.html"
    path.write_text(page, encoding="utf-8")
    return path


__all__ = ["UNSORTED", "summary_numbers", "summary_payload", "write_page", "write_summary"]
