"""Part 2 measurement: N full runs (analysis + summary = 2 counted calls each) on one model, then a
report: schema-valid rate over the runs, cost and duration per run, routing agreement between runs.

Every record is scrubbed at write time (session_id / uuid placeholders, every e-mail address
masked). A run whose record exists is skipped, so a stopped batch resumes without new calls for
the runs already done. A provider error (error envelope, binary missing, no valid JSON twice,
cap reached) stops the batch: exit 1, the records written so far stay.
"""

from __future__ import annotations

import json
from datetime import date
from itertools import combinations
from pathlib import Path

from . import analysis, report, routing
from .demo import load_reviews
from .providers import ProviderError, append_row, recording_key
from .providers.base import read_rows, write_json


def run_once(n: int, provider, reviews, cfg, today: date, out: Path) -> dict:
    result = analysis.analyze(
        reviews, provider, today, cfg["sla_working_days"], cfg["teams"], strict=True
    )
    _record_call(out, n, "analysis", provider.model, result)
    analyses = result["analyses"]
    routes = routing.route(reviews, analyses, cfg, today)
    recurring = routing.recurring_problems(reviews, analyses, routes, cfg, today)
    numbers = report.summary_numbers(reviews, analyses, routes, recurring, cfg["default_team"])
    summary = analysis.summarize(report.summary_payload(numbers), provider, strict=True)
    _record_call(out, n, "summary", provider.model, summary)
    costs = [c for c in (result["cost_usd"], summary["cost_usd"]) if c is not None]
    durations = [d for d in (result["duration_ms"], summary["duration_ms"]) if d is not None]
    record = {
        "run": n,
        "requested_model": provider.model,
        "analysis": {
            "reported_model": result["model"],
            "schema_valid": result["schema_valid"],
            "complete": result["complete"],
            "problems": result["problems"],
            "cost_usd": result["cost_usd"],
            "model_costs_usd": result["model_costs_usd"],
            "duration_ms": result["duration_ms"],
        },
        "summary": {
            "reported_model": summary["model"],
            "valid": summary["valid"],
            "source": summary["source"],
            "text": summary["text"],
            "cost_usd": summary["cost_usd"],
            "model_costs_usd": summary["model_costs_usd"],
            "duration_ms": summary["duration_ms"],
        },
        "cost_usd": round(sum(costs), 6) if costs else None,
        "duration_ms": sum(durations) if durations else None,
        "routes": [
            {k: t[k] for k in ("id", "team", "urgency", "due", "task", "flags")} for t in routes
        ],
        "analyses": [
            {k: a[k] for k in ("id", "origin", "sentiment", "category", "urgency", "summary")}
            for a in analyses
        ],
    }
    write_json(out / f"run-{n}.json", record)
    return record


def _record_call(out: Path, n: int, kind: str, model: str, result: dict) -> None:
    if result["envelope"] is None:
        return
    append_row(
        out / "envelopes.jsonl",
        {
            "run": n,
            "kind": kind,
            "model": model,
            "prompt_hash": recording_key(model, result["prompt"]),
            "envelope": result["envelope"],
        },
    )


def run_batch(runs: int, provider, data, config, today: date, out) -> tuple[int, str]:
    """(exit code, message). Runs 1..runs into `out`; existing run records are kept and skipped."""
    out = Path(out)
    reviews = load_reviews(data)
    cfg = routing.load_config(config)
    done = 0
    for n in range(1, runs + 1):
        if (out / f"run-{n}.json").is_file():
            continue
        try:
            run_once(n, provider, reviews, cfg, today, out)
        except ProviderError as exc:
            return 1, f"stopped in run {n}: {exc}"
        done += 1
    return 0, f"{done} new run(s), {runs - done} already recorded"


def agreement(records: list[dict], key: str) -> dict:
    """Reviews that got the same `key` in every run, and the mean agreement over run pairs."""
    per_run = [{t["id"]: t[key] for t in r["routes"]} for r in records]
    ids = sorted(set().union(*per_run)) if per_run else []
    same = [i for i in ids if len({run.get(i) for run in per_run}) == 1]
    pairs = list(combinations(per_run, 2))
    mean = (
        sum(sum(a.get(i) == b.get(i) for i in ids) / len(ids) for a, b in pairs) / len(pairs)
        if pairs and ids
        else None
    )
    differ = {i: [run.get(i) for run in per_run] for i in ids if i not in same}
    return {
        "same_in_all_runs": len(same),
        "reviews": len(ids),
        "pairwise_mean": round(mean, 4) if mean is not None else None,
        "differ": differ,
    }


def summarize_runs(out, calls=None) -> dict:
    out = Path(out)
    records = sorted(
        (json.loads(p.read_text(encoding="utf-8")) for p in out.glob("run-*.json")),
        key=lambda r: r["run"],
    )
    counted = read_rows(calls) if calls else []
    return {
        "runs": len(records),
        "requested_models": sorted({r["requested_model"] for r in records}),
        "reported_models": sorted(
            {r[k]["reported_model"] for r in records for k in ("analysis", "summary")} - {None}
        ),
        "analysis_schema_valid": sum(r["analysis"]["schema_valid"] for r in records),
        "analysis_complete": sum(r["analysis"]["complete"] for r in records),
        "summary_valid": sum(r["summary"]["valid"] for r in records),
        "per_run": [
            {"run": r["run"], "cost_usd": r["cost_usd"], "duration_ms": r["duration_ms"]}
            for r in records
        ],
        "cost_usd_total": round(sum(r["cost_usd"] or 0 for r in records), 6),
        "team_agreement": agreement(records, "team"),
        "urgency_agreement": agreement(records, "urgency"),
        "counted_calls": len(counted),
        "retries": sum(1 for c in counted if str(c.get("kind", "")).endswith("-retry")),
    }


def summary_markdown(s: dict) -> str:
    n = s["runs"]
    team, urg = s["team_agreement"], s["urgency_agreement"]
    lines = [
        "# Live runs",
        "",
        f"- Runs: {n}; requested model(s): {', '.join(s['requested_models']) or 'none'}; "
        f"reported: {', '.join(s['reported_models']) or 'none'}",
        f"- Analysis answers that pass the schema: {s['analysis_schema_valid']}/{n}; "
        f"complete (every review once, no problem): {s['analysis_complete']}/{n}",
        f"- Summary answers accepted (schema and number check): {s['summary_valid']}/{n}",
        f"- Counted calls: {s['counted_calls']} (retries {s['retries']})",
        f"- Same team in all runs: {team['same_in_all_runs']}/{team['reviews']} reviews; "
        f"same urgency: {urg['same_in_all_runs']}/{urg['reviews']}",
        "",
        "| Run | Cost USD (API-equivalent) | Duration ms |",
        "|---|---:|---:|",
    ]
    lines += [f"| {r['run']} | {r['cost_usd']} | {r['duration_ms']} |" for r in s["per_run"]]
    return "\n".join(lines) + "\n"


def write_summary(out, calls=None) -> dict:
    out = Path(out)
    s = summarize_runs(out, calls)
    write_json(out / "live-summary.json", s)
    (out / "live-summary.md").write_text(summary_markdown(s), encoding="utf-8")
    return s
