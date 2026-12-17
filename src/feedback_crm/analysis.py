"""Step 2 analysis: one LLM call for the whole batch, checked against a JSON schema written here.

A review the model missed or returned broken falls back to a cached analysis of the same review,
else to a rule-based one (Unsorted, a person decides), so nothing is lost and every fallback is
flagged. A second call writes the AI part of the management summary (step 5); every number in it
must come from the numbers the code computed.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from pathlib import Path
from typing import Any

from . import routing
from .providers import BudgetExceeded, ProviderError

ROOT = Path(__file__).resolve().parents[2]
PROMPT_FILE = ROOT / "prompts" / "analysis.md"
SUMMARY_PROMPT_FILE = ROOT / "prompts" / "summary.md"
SIGNATURE = "Customer care, Brdovka Sport"

CATEGORIES = [
    "Delivery",
    "Returns and exchanges",
    "Warranty claims",
    "Product quality",
    "Store staff",
    "Store environment",
    "Stock availability",
    "Prices and promotions",
    "E-shop and payments",
    "Assortment",
    "Praise",
    "Unsorted",
]
UNSORTED = "Unsorted"
SENTIMENTS = ["positive", "neutral", "negative"]
TONES = ["matter-of-fact", "satisfied", "delighted", "disappointed", "angry", "impatient"]
URGENCIES = routing.URGENCIES
FACT_KEYS = ["order", "product", "store", "amount", "deadline"]
ENUMS = {"sentiment": SENTIMENTS, "tone": TONES, "category": CATEGORIES, "urgency": URGENCIES}
TEXTS = ["urgency_reason", "summary", "reply_draft", "next_step"]
FLAGS = ["churn_risk", "legal_risk", "awaits_reply"]
ONE_LINE = ["urgency_reason", "summary", "next_step"]  # the reply draft keeps its lines

# Fields of a review the model sees. The customer's e-mail address stays out of the prompt.
PROMPT_FIELDS = ["id", "source", "channel", "date", "rating", "text", "order", "store", "product"]
PUBLIC_SOURCES = ["google", "review_portal"]
CHANGED = "review text changed since the recording"
DUPLICATE = "the answer has more than one analysis for this review, none is used"
ISO_DAY = r"^\d{4}-\d{2}-\d{2}$"
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class AnalysisError(Exception):
    """The answer of the model cannot be used at all (no JSON object, wrong top level)."""


# --- the schema and a small validator for it ---------------------------------------------------


def analysis_item_schema() -> dict:
    nullable = {"type": ["string", "null"]}
    item = {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "sentiment": {"type": "string", "enum": SENTIMENTS},
            "tone": {"type": "string", "enum": TONES},
            "category": {"type": "string", "enum": CATEGORIES},
            "urgency": {"type": "string", "enum": URGENCIES},
            "urgency_reason": {"type": "string"},
            "summary": {"type": "string", "minLength": 1},
            "facts": {
                "type": "object",
                "properties": {k: nullable for k in FACT_KEYS},
                "required": FACT_KEYS,
                "additionalProperties": False,
            },
            "churn_risk": {"type": "boolean"},
            "legal_risk": {"type": "boolean"},
            "awaits_reply": {"type": "boolean"},
            "due_date": {"type": ["string", "null"], "pattern": ISO_DAY},
            "reply_draft": {"type": "string"},
            "next_step": {"type": "string"},
        },
        "additionalProperties": False,
    }
    item["required"] = list(item["properties"])
    return item


def analysis_schema() -> dict:
    return {
        "type": "object",
        "properties": {"analyses": {"type": "array", "items": analysis_item_schema()}},
        "required": ["analyses"],
        "additionalProperties": False,
    }


def summary_schema() -> dict:
    line = {"type": "string", "minLength": 1}
    return {
        "type": "object",
        "properties": {
            "findings": {"type": "array", "items": line, "minItems": 3, "maxItems": 3},
            "recommendations": {"type": "array", "items": line, "minItems": 2, "maxItems": 3},
        },
        "required": ["findings", "recommendations"],
        "additionalProperties": False,
    }


JSON_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "null": type(None),
}


def _is_type(value: Any, name: str) -> bool:
    if name in ("integer", "number"):
        if isinstance(value, bool) or not isinstance(value, int | float):
            return False
        return name == "number" or float(value).is_integer()
    return isinstance(value, JSON_TYPES[name])


def schema_errors(value: Any, schema: dict, path: str = "$") -> list[str]:
    """Errors of `value` against the subset of JSON Schema used here (type, enum, properties,
    required, additionalProperties, items, minItems, maxItems, minLength, pattern)."""
    types = schema.get("type")
    if types is not None:
        names = types if isinstance(types, list) else [types]
        if not any(_is_type(value, t) for t in names):
            return [f"{path}: expected {' or '.join(names)}, got {type(value).__name__}"]
    errors = []
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} is not one of the allowed values")
    if isinstance(value, str):
        if len(value.strip()) < schema.get("minLength", 0):
            errors.append(f"{path}: empty text")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append(f"{path}: {value!r} does not match {schema['pattern']}")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: missing {key}")
        for key, item in value.items():
            if key in props:
                errors += schema_errors(item, props[key], f"{path}.{key}")
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}: unexpected key {key!r}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            errors.append(f"{path}: fewer than {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: more than {schema['maxItems']} items")
        if "items" in schema:
            for i, item in enumerate(value):
                errors += schema_errors(item, schema["items"], f"{path}[{i}]")
    return errors


# --- prompt -----------------------------------------------------------------------------------


def prompt_row(review: dict) -> dict:
    """What the model sees of one review: the data fields, the name and how we can reply."""
    row = {k: review[k] for k in PROMPT_FIELDS if review.get(k) is not None}
    customer = review.get("customer") or {}
    if customer.get("name"):
        row["name"] = customer["name"]
    if customer.get("email"):
        row["contact"] = "e-mail"
    elif review.get("source") in PUBLIC_SOURCES:
        row["contact"] = "public reply"
    else:
        row["contact"] = "none"
    return row


def review_hash(review: dict) -> str:
    """Short fingerprint of what the model saw; a cached item counts only for the same review."""
    text = json.dumps(prompt_row(review), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def long_date(day: date) -> str:
    """'Friday 20 November 2026'"""
    return f"{day:%A} {day.day} {day:%B %Y}"


def promised_sla(sla: dict) -> dict:
    """SLA days the drafts promise: the urgencies that get a deadline."""
    return {u: sla[u] for u in ("high", "medium")}


def build_prompt(reviews, today: date, sla: dict, teams, template_file=PROMPT_FILE) -> str:
    """The prompt with today, the categories, the teams, the SLA words and the reviews (as JSON)."""
    text = Path(template_file).read_text(encoding="utf-8")
    for urgency, days in promised_sla(sla).items():
        name = urgency.upper()
        text = text.replace(
            f"{{{{DEADLINE_{name}_AFTER_MESSAGE}}}}", routing.deadline_words(days, True)
        ).replace(f"{{{{DEADLINE_{name}}}}}", routing.deadline_words(days))
    values = {
        "TODAY": long_date(today),
        "TONES": ", ".join(TONES),
        "CATEGORIES": ", ".join(CATEGORIES),
        "TEAMS": ", ".join(teams),
        "SIGNATURE": SIGNATURE,
        "SCHEMA": json.dumps(analysis_schema(), indent=1),
    }
    for key, value in values.items():
        text = text.replace(f"{{{{{key}}}}}", value)
    # Last, so that braces inside review texts are never read as placeholders.
    batch = [prompt_row(r) for r in reviews]
    return text.replace("{{REVIEWS}}", json.dumps(batch, ensure_ascii=False, indent=1))


# --- reading and checking the answer ----------------------------------------------------------


def json_from_text(text: str) -> dict | None:
    """The JSON object of a reply: a fenced block first, then the outermost braces."""
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    candidates = [fenced.group(1)] if fenced else []
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    for c in candidates:
        try:
            value = json.loads(c)
        except (ValueError, RecursionError):
            continue
        if isinstance(value, dict):
            return value
    return None


def clean_text(value: Any) -> Any:
    """Plain hyphen instead of en and em dashes, no control characters, in every string."""
    if isinstance(value, str):
        return CONTROL_CHARS.sub("", value.replace("–", "-").replace("—", "-"))
    if isinstance(value, list):
        return [clean_text(v) for v in value]
    if isinstance(value, dict):
        return {k: clean_text(v) for k, v in value.items()}
    return value


def item_problem(item: dict) -> str | None:
    """First schema error of one item, or a date that is not a calendar day."""
    errors = schema_errors(item, analysis_item_schema())
    if errors:
        return errors[0].split(": ", 1)[1]
    if item["due_date"] is not None:
        try:
            date.fromisoformat(item["due_date"])
        except ValueError:
            return f"due_date {item['due_date']!r} is not a calendar day"
    return None


def validate(answer: Any, reviews, changed=()) -> tuple[dict, list[str]]:
    """(valid analyses by id, problems). Only valid items for known ids are kept.

    Every copy of an id counts, valid or not: an id the answer gives twice is a problem for that
    id, so neither copy is used and the review falls back (flagged).
    `changed` = ids whose review differs from the recorded one: their cached item is not used.
    """
    known = {r["id"] for r in reviews}
    found: dict[str, dict] = {}
    seen: set[str] = set()
    problems: list[str] = []
    items = answer.get("analyses") if isinstance(answer, dict) else None
    if not isinstance(items, list):
        return {}, ["answer has no list 'analyses'"]
    if isinstance(answer, dict) and set(answer) != {"analyses"}:
        problems.append(f"answer has unexpected keys {sorted(set(answer) - {'analyses'})}")
    for item in items:
        if not isinstance(item, dict):
            problems.append("an item is not an object")
            continue
        rid = item.get("id")
        if not isinstance(rid, str) or rid not in known:
            problems.append(f"unknown review id {rid!r} rejected")
            continue
        if rid in seen:
            problems.append(f"{rid}: {DUPLICATE}")
            found.pop(rid, None)
            continue
        seen.add(rid)
        if rid in changed:
            problems.append(f"{rid}: {CHANGED}")
            continue
        problem = item_problem(item)
        if problem:
            problems.append(f"{rid}: {problem}")
            continue
        clean = {k: item[k] for k in ["id", *ENUMS, *TEXTS, *FLAGS, "due_date"]}
        for key in ONE_LINE:
            clean[key] = " ".join(clean[key].split())
        clean["facts"] = {k: item["facts"][k] for k in FACT_KEYS}
        clean["origin"] = "ai"
        found[rid] = clean
    for r in reviews:
        if r["id"] not in found and not any(p.startswith(r["id"] + ":") for p in problems):
            problems.append(f"{r['id']}: missing from the answer")
    return found, problems


def fallback_analysis(review: dict, reason: str) -> dict:
    """Rule-based analysis when no AI answer is usable: Unsorted, medium, a person decides."""
    rating = review.get("rating", 3)
    sentiment = "negative" if rating <= 2 else "neutral" if rating == 3 else "positive"
    return {
        "id": review["id"],
        "sentiment": sentiment,
        "tone": "matter-of-fact",
        "category": UNSORTED,
        "urgency": "medium",
        "urgency_reason": "No AI analysis, a person reviews this case.",
        "summary": f"Review without an AI analysis ({reason}).",
        "reply_draft": "",
        "next_step": "Read the review, sort it by hand and decide about a reply.",
        "churn_risk": False,
        "legal_risk": False,
        "awaits_reply": rating <= 3,
        "due_date": None,
        "facts": {
            "order": review.get("order"),
            "product": review.get("product"),
            "store": review.get("store"),
            "amount": None,
            "deadline": None,
        },
        "origin": "fallback",
        "error": reason,
    }


def urgency_guard(analysis: dict) -> dict:
    """Business rule in code: churn or legal risk always means urgency high."""
    if (analysis["churn_risk"] or analysis["legal_risk"]) and analysis["urgency"] != "high":
        analysis["urgency_model"] = analysis["urgency"]
        analysis["urgency"] = "high"
        # The draft was written for the model's urgency; its deadline may be too slow now.
        analysis["urgency_reason"] = (
            f"{analysis['urgency_reason'].rstrip()} (check the deadline in the reply draft)"
        )
    return analysis


def finalize(answer: Any, reviews, changed=(), cached: dict | None = None):
    """Analyses in input order: valid AI item, else cached item, else rule-based fallback."""
    found, problems = validate(answer, reviews, changed)
    cached = cached or {}
    result = []
    for r in reviews:
        a = found.get(r["id"])
        if a is None:
            mine = [p.split(": ", 1)[1] for p in problems if p.startswith(r["id"] + ":")]
            reason = DUPLICATE if DUPLICATE in mine else mine[0] if mine else "no AI answer"
            if r["id"] in cached:
                a = dict(cached[r["id"]], origin="cache", error=reason)
            else:
                a = fallback_analysis(r, reason)
        result.append(clean_text(urgency_guard(a)))
    return result, problems


# --- cache ------------------------------------------------------------------------------------


def load_cache(path) -> tuple[dict | None, str | None]:
    """(record, None) or (None, 'missing' / 'damaged')."""
    if path is None:
        return None, "not given"
    path = Path(path)
    if not path.exists():
        return None, "missing"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return None, "damaged"
    if not isinstance(data, dict) or not isinstance(data.get("answer"), dict):
        return None, "damaged"
    return data, None


def cached_items(cache: dict | None, reviews) -> tuple[dict, set]:
    """Valid cached items of reviews unchanged since the recording, and the changed ids."""
    if not cache:
        return {}, set()
    hashes = cache.get("fingerprints") if isinstance(cache.get("fingerprints"), dict) else {}
    changed = {r["id"] for r in reviews if hashes.get(r["id"]) != review_hash(r)}
    found, _ = validate(cache["answer"], reviews, changed)
    return found, changed


def save_cache(answer, completion, reviews, today: date, sla: dict, path) -> dict:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "model": completion.requested_model,
        "reported_model": completion.reported_model,
        "today": today.isoformat(),
        "sla": promised_sla(sla),
        "reviews": [r["id"] for r in reviews],
        "fingerprints": {r["id"]: review_hash(r) for r in reviews},
        "answer": answer,
    }
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return record


# --- entry point ------------------------------------------------------------------------------


def analyze(
    reviews,
    provider,
    today: date,
    sla: dict,
    teams,
    cache_path=None,
    record: bool = False,
    prompt_file=PROMPT_FILE,
    strict: bool = False,
) -> dict:
    """Run step 2. `record=True` saves an answer without problems to `cache_path`.

    A provider error (no answer at all) uses the cache, else the rule-based fallback for every
    review; with `record=True`, `strict=True` (live runs) or a used-up budget it is raised instead.
    """
    cache, cache_error = load_cache(cache_path)
    cached, changed = cached_items(cache, reviews)
    prompt = build_prompt(reviews, today, sla, teams, prompt_file)
    done, answer, call_error = None, None, None
    try:
        done = provider.complete(prompt, "analysis")
    except BudgetExceeded:
        raise
    except ProviderError as exc:
        if record or strict:
            raise
        call_error = str(exc)
    if done is not None:
        answer = json_from_text(done.text)
        if answer is None:
            call_error = "the reply holds no JSON object"
    analyses, problems = finalize(answer, reviews, (), cached)
    if call_error:
        problems.insert(0, f"no usable answer: {call_error}")
    schema_valid = answer is not None and not schema_errors(answer, analysis_schema())
    complete = schema_valid and not problems
    saved = False
    if record and done is not None and complete:
        save_cache(answer, done, reviews, today, sla, cache_path)
        saved = True
    if done is None:
        where = f"cache {cache_error}" if cache is None else "cache"
        source = f"{provider.name} failed ({call_error}) -> {where} and rule-based fallback"
    else:
        source = f"{provider.name} ({done.reported_model})"
        if record:
            source += ", saved to the cache" if saved else ", NOT saved: the answer has problems"
    if cache is not None and cache.get("sla") not in (None, promised_sla(sla)):
        problems.append("the cached drafts promise the SLA of the recording, not of the config")
    if cached and cache.get("today") not in (None, today.isoformat()):
        problems.append(
            f"the cached drafts count deadlines from the recording day ({cache['today']}), "
            f"this run from {today.isoformat()}: check the dates in them"
        )
    return {
        "analyses": analyses,
        "source": source,
        "provider": provider.name,
        "model": done.reported_model if done else None,
        "problems": problems,
        "schema_valid": schema_valid,
        "complete": complete,
        "analysed": sum(a["origin"] == "ai" for a in analyses),
        "from_cache": sum(a["origin"] == "cache" for a in analyses),
        "fallback": sum(a["origin"] == "fallback" for a in analyses),
        "unsorted": sum(a["category"] == UNSORTED for a in analyses),
        "saved": saved,
        "cost_usd": done.cost_usd if done else None,
        "model_costs_usd": done.model_costs_usd if done else {},
        "duration_ms": done.duration_ms if done else None,
        "envelope": done.envelope if done else None,
        "prompt": prompt,
    }


# --- second call: summary for management ------------------------------------------------------

NUMBER = re.compile(r"\d+(?:\.\d+)?")
PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|percent)")


def payload_text(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=1)


def computed_percents(value: Any, key: str = "") -> set[str]:
    """Every percentage the code computed: the values of the `*_pct` keys in the payload."""
    if isinstance(value, dict):
        return set().union(set(), *(computed_percents(v, k) for k, v in value.items()))
    if isinstance(value, list):
        return set().union(set(), *(computed_percents(v) for v in value))
    return {str(value)} if key.endswith("_pct") else set()


def check_summary(answer: Any, payload: dict) -> dict:
    """The cleaned summary, or AnalysisError: schema, then only numbers from the input, and a
    number with '%' must be a percentage the code computed."""
    errors = schema_errors(answer, summary_schema())
    if errors:
        raise AnalysisError(f"summary does not match the schema ({errors[0]})")
    allowed = set(NUMBER.findall(payload_text(payload)))
    percents = computed_percents(payload)
    clean = {}
    for key in ("findings", "recommendations"):
        for item in answer[key]:
            unknown = [n for n in NUMBER.findall(item) if n not in allowed]
            if unknown:
                raise AnalysisError(f"{key}: number {unknown[0]} is not in the input numbers")
            wrong = [n for n in PERCENT.findall(item) if n not in percents]
            if wrong:
                raise AnalysisError(f"{key}: {wrong[0]}% is not a share computed by the code")
        clean[key] = [clean_text(" ".join(i.split())) for i in answer[key]]
    return clean


def build_summary_prompt(payload: dict, template_file=SUMMARY_PROMPT_FILE) -> str:
    text = Path(template_file).read_text(encoding="utf-8")
    text = text.replace("{{SCHEMA}}", json.dumps(summary_schema(), indent=1))
    return text.replace("{{DATA}}", payload_text(payload))


def summarize(
    payload: dict, provider, record: bool = False, prompt_file=SUMMARY_PROMPT_FILE, strict=False
):
    """Second call on the numbers the code computed: {text or None, source, valid, cost...}."""
    prompt = build_summary_prompt(payload, prompt_file)
    try:
        done = provider.complete(prompt, "summary")
    except BudgetExceeded:
        raise
    except ProviderError as exc:
        if record or strict:
            raise
        return _summary(None, f"{provider.name} failed ({exc})", False, None, prompt)
    try:
        text = check_summary(json_from_text(done.text), payload)
    except AnalysisError as exc:
        return _summary(None, f"{provider.name}: summary rejected ({exc})", False, done, prompt)
    return _summary(text, f"{provider.name} ({done.reported_model})", True, done, prompt)


def _summary(text, source, valid, done, prompt) -> dict:
    return {
        "text": text,
        "source": source,
        "valid": valid,
        "model": done.reported_model if done else None,
        "cost_usd": done.cost_usd if done else None,
        "model_costs_usd": done.model_costs_usd if done else {},
        "duration_ms": done.duration_ms if done else None,
        "envelope": done.envelope if done else None,
        "prompt": prompt,
    }
