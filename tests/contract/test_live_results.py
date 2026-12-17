"""The committed live run (results/live, docs/RESULTS.md R5-R14): the report can be rebuilt from
the committed records, the files hold nothing private, and every number in the docs is the one
in the summary."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
from datetime import datetime
from itertools import combinations

from conftest import ROOT, run_cli

from feedback_crm.providers.base import SESSION_PLACEHOLDER, UUID_PLACEHOLDER

LIVE = ROOT / "results" / "live"
RESULT_FILES = [
    "calls.jsonl",
    "envelopes.jsonl",
    "live-summary.json",
    "live-summary.md",
    *[f"run-{n}.json" for n in range(1, 6)],
]
COMMIT = "f58fe25"

_spec = importlib.util.spec_from_file_location(
    "check_results", ROOT / "scripts" / "check_results.py"
)
check_results = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_results)


def summary() -> dict:
    return json.loads((LIVE / "live-summary.json").read_text(encoding="utf-8"))


def expected_values(s: dict) -> dict[str, float]:
    """The value of each live row, computed from the summary file."""
    n = s["runs"]
    return {
        "R5": n,
        "R6": s["analysis_schema_valid"],
        "R7": s["analysis_complete"],
        "R8": s["summary_valid"],
        "R9": s["team_agreement"]["same_in_all_runs"],
        "R10": s["urgency_agreement"]["same_in_all_runs"],
        "R11": round(sum(r["cost_usd"] for r in s["per_run"]) / n, 6),
        "R12": round(sum(r["duration_ms"] for r in s["per_run"]) / n),
        "R13": s["cost_usd_total"],
        "R14": s["counted_calls"],
    }


def jsonl(path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def test_fresh_report_over_the_committed_rows_equals_the_committed_summary(tmp_path):
    work = tmp_path / "live"
    work.mkdir()
    for p in [*LIVE.glob("run-*.json"), LIVE / "calls.jsonl"]:
        shutil.copy(p, work / p.name)
    code, shown = run_cli(["live-report", "--out", str(work), "--calls", str(work / "calls.jsonl")])
    assert code == 0
    for name in ("live-summary.json", "live-summary.md"):  # byte-equal, not only field-equal
        assert (work / name).read_bytes() == (LIVE / name).read_bytes(), name
    assert shown == (LIVE / "live-summary.md").read_text(encoding="utf-8")


def test_summary_numbers_equal_a_recount_of_the_raw_records():
    s = summary()
    runs = [json.loads((LIVE / f"run-{n}.json").read_text(encoding="utf-8")) for n in range(1, 6)]
    calls = jsonl(LIVE / "calls.jsonl")
    envelopes = jsonl(LIVE / "envelopes.jsonl")
    assert s["runs"] == len(runs) == 5 and s["counted_calls"] == len(calls) and s["retries"] == 0
    assert s["analysis_schema_valid"] == sum(r["analysis"]["schema_valid"] is True for r in runs)
    assert s["analysis_complete"] == sum(r["analysis"]["complete"] is True for r in runs)
    assert s["summary_valid"] == sum(r["summary"]["valid"] is True for r in runs)
    for r, row in zip(runs, s["per_run"], strict=True):
        a, m = r["analysis"], r["summary"]
        # a run's stored totals are the sum of its two calls, so shortened values change none
        assert round(a["cost_usd"] + m["cost_usd"], 6) == r["cost_usd"] == row["cost_usd"]
        assert a["duration_ms"] + m["duration_ms"] == r["duration_ms"] == row["duration_ms"]
        for part in (a, m):
            assert part["cost_usd"] == sum(part["model_costs_usd"].values())
    assert round(sum(r["cost_usd"] for r in runs), 6) == s["cost_usd_total"]
    by_run = {(e["run"], e["kind"]): e["envelope"] for e in envelopes}
    assert len(envelopes) == len(by_run) == 10
    for r in runs:
        assert by_run[(r["run"], "analysis")]["total_cost_usd"] == r["analysis"]["cost_usd"]
        assert by_run[(r["run"], "summary")]["total_cost_usd"] == r["summary"]["cost_usd"]
        assert by_run[(r["run"], "analysis")]["duration_ms"] == r["analysis"]["duration_ms"]
    for key, name in (("team", "team_agreement"), ("urgency", "urgency_agreement")):
        per_run = [{t["id"]: t[key] for t in r["routes"]} for r in runs]
        ids = sorted(per_run[0])
        assert all(sorted(p) == ids for p in per_run)
        same = [i for i in ids if len({p[i] for p in per_run}) == 1]
        pairs = [sum(a[i] == b[i] for i in ids) / len(ids) for a, b in combinations(per_run, 2)]
        got = s[name]
        assert (got["same_in_all_runs"], got["reviews"]) == (len(same), len(ids))
        assert got["pairwise_mean"] == round(sum(pairs) / len(pairs), 4)
        assert got["differ"] == {i: [p[i] for p in per_run] for i in ids if i not in same}


def test_committed_live_files_hold_no_address_no_other_id_and_the_planned_calls():
    names = sorted(p.name for p in LIVE.iterdir())
    assert names == sorted([*RESULT_FILES, "run-log.txt"])  # the empty lock file is not a result
    email = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}")
    uuid = re.compile(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    )
    found_ids = set()
    for p in LIVE.iterdir():
        text = p.read_text(encoding="utf-8")
        assert not email.search(text), f"{p.name}: an e-mail address"
        assert not re.search(r"\d{9,}", text), f"{p.name}: a digit run of nine or more"
        assert "/home/" not in text, f"{p.name}: a host path"
        found_ids |= set(uuid.findall(text))
    assert found_ids == {SESSION_PLACEHOLDER, UUID_PLACEHOLDER}
    calls = jsonl(LIVE / "calls.jsonl")
    assert [c["n"] for c in calls] == list(range(1, 11))
    assert [c["kind"] for c in calls] == ["analysis", "summary"] * 5
    assert {c["model"] for c in calls} == {"claude-sonnet-5-5"}
    stamps = [datetime.fromisoformat(c["ts"]) for c in calls]
    assert stamps == sorted(stamps) and {t.date().isoformat() for t in stamps} == {"2026-12-17"}


def test_every_live_number_in_results_readme_and_live_md_equals_the_summary_file():
    expected = expected_values(summary())
    results = (ROOT / "docs" / "RESULTS.md").read_text(encoding="utf-8")
    rows, problems = check_results.parse_results(results)
    assert problems == []
    for rid, want in expected.items():
        row = rows[rid]
        assert float(row["Value"]) == want, rid
        assert (
            row["Commit"] == COMMIT
            and row["Environment"] == "E2"
            and row["Date (UTC)"] == "2026-12-17"
        )
        assert (ROOT / row["Raw"]).is_file() and row["Raw"].startswith("results/live/")
    assert "Used: 10 of 12, 0 retries" in results
    assert "E2: live run of docs/LIVE.md" in results and "Claude Code CLI 2.1.318" in results
    for doc in ("README.md", "docs/LIVE.md"):
        text = (ROOT / doc).read_text(encoding="utf-8")
        for rid, want in expected.items():
            found = re.findall(r"(\d+(?:\.\d+)?) \[" + rid + r"\]", text)
            assert found, f"{doc}: no number with [{rid}]"
            assert all(float(x) == want for x in found), f"{doc}: [{rid}] {found} != {want}"
    # the run count is also quoted next to the review count of the demo rows (15 reviews routed, R2)
    assert float(rows["R2"]["Value"]) == summary()["team_agreement"]["reviews"]


def test_the_docs_say_what_the_run_shows_and_no_more():
    old = ("not run yet", "no live run yet", "Nothing ran live", "Used: 0", "plan, not run")
    for doc in ("README.md", "docs/LIVE.md", "docs/RESULTS.md"):
        text = (ROOT / doc).read_text(encoding="utf-8")
        assert not [x for x in old if x in text], doc
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for needed in (
        "stable across five runs and always schema-valid",
        "Stability is not correctness",
        "agreement with a human labeler was not measured",
        "One model",
        "one invented retailer",
        "not accuracy",
        "not money paid",
        "shortened to six decimals",
    ):
        assert needed in readme, needed
    for claim in ("accurate", "as good as", "correct team", "production"):
        assert claim not in readme, claim
    decisions = (ROOT / "docs" / "DECISIONS.md").read_text(encoding="utf-8")
    assert (
        "## Routing agreement between runs" in decisions
        and "It does\nnot measure accuracy" in decisions
    )
    assert (
        (ROOT / "docs" / "LIVE.md")
        .read_text(encoding="utf-8")
        .startswith("# Live measurement (part 2): run on 2026-12-17")
    )
