from __future__ import annotations

import copy
import io
import json
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path

import pytest

from feedback_crm import actions, analysis, cli, demo, routing
from feedback_crm.providers import FakeProvider
from feedback_crm.providers import claude_cli as claude_cli_module
from feedback_crm.providers.fake import scripted

ROOT = Path(__file__).resolve().parents[1]
CAPTURED = Path(__file__).parent / "fixtures" / "captured"
BAD = Path(__file__).parent / "bad_samples"
DAY = date(2026, 11, 20)  # Friday, the demo day
DASHES = ("–", "—")
SIG = analysis.SIGNATURE
GOOD_SUMMARY = {
    "findings": [
        "11 of 15 reviews are negative.",
        "Delivery has 2 complaints (R01, R13).",
        "The Larch Winter jacket has 2 zip complaints (R05, R06).",
    ],
    "recommendations": [
        "Purchasing checks the zip with the supplier.",
        "Logistics checks the delivery promise on the web.",
    ],
}


def load_captured(name: str) -> dict:
    return json.loads((CAPTURED / name).read_text())


@pytest.fixture
def clock():
    t = [1_000.0]

    def now() -> float:
        t[0] += 1.0
        return t[0]

    return now


@pytest.fixture(autouse=True)
def no_real_claude(monkeypatch):
    """Safety net: a test that forgets to inject a runner fails instead of starting a process."""

    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to start a real claude process")

    monkeypatch.setattr(claude_cli_module, "default_runner", refuse)


def reviews() -> list[dict]:
    return demo.load_reviews(demo.DATA_FILE)


def config() -> dict:
    return routing.load_config()


def raw_rows() -> list[dict]:
    return json.loads(demo.DATA_FILE.read_text(encoding="utf-8"))


def good_item(rid, **changes) -> dict:
    item = {
        "id": rid,
        "sentiment": "negative",
        "tone": "disappointed",
        "category": "Delivery",
        "urgency": "medium",
        "urgency_reason": "A concrete problem.",
        "summary": "The parcel came late.",
        "facts": {"order": None, "product": None, "store": None, "amount": None, "deadline": None},
        "churn_risk": False,
        "legal_risk": False,
        "awaits_reply": True,
        "due_date": None,
        "reply_draft": f"Hello,\nwe will check it within 3 working days.\n{SIG}",
        "next_step": "Check the parcel with the carrier.",
    }
    item.update(changes)
    return item


def good_answer(revs) -> dict:
    return {"analyses": [good_item(r["id"]) for r in revs]}


def answering(*answers, model="fake-model") -> FakeProvider:
    """A fake provider that returns the given answers (dicts become JSON text) one per call."""
    queue = [a if isinstance(a, str) else json.dumps(a, ensure_ascii=False) for a in answers]

    def respond(prompt):
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return FakeProvider(respond, model=model)


def demo_provider() -> FakeProvider:
    return FakeProvider(scripted(demo.FAKE_ANSWERS), model="fake-model")


def analyze(revs, provider=None, **kw) -> dict:
    cfg = config()
    return analysis.analyze(
        revs,
        provider or demo_provider(),
        kw.pop("today", DAY),
        cfg["sla_working_days"],
        cfg["teams"],
        **kw,
    )


def recorded():
    """Reviews and the scripted demo analyses (the fake provider of the demo)."""
    revs = reviews()
    return revs, analyze(revs)["analyses"]


def flow(revs, analyses, out, cfg=None, today=DAY):
    """Steps 3 and 4 into `out`."""
    cfg = cfg or config()
    routes = routing.route(revs, analyses, cfg, today)
    recurring = routing.recurring_problems(revs, analyses, routes, cfg, today)
    done = actions.write_actions(out, revs, analyses, routes, recurring, cfg, today)
    return routes, recurring, done


def run_cli(argv) -> tuple[int, str]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = cli.main(argv)
    return code, buf.getvalue()


def run_demo(tmp_path, *argv, provider=None, monkeypatch=None, name="out"):
    """`demo` into tmp_path/name; returns (exit code, stdout, out dir)."""
    out = tmp_path / name
    if provider is not None:
        monkeypatch.setattr(cli, "make_provider", lambda args: provider)
    code, stdout = run_cli(["demo", *argv, "--out", str(out)])
    return code, stdout, out


def files(folder, pattern="**/*") -> list[Path]:
    return sorted(p for p in Path(folder).glob(pattern) if p.is_file())


def tools(done, rid) -> list[str]:
    case = next(c for c in done["cases"] if c["id"] == rid)
    return sorted(a["tool"] for a in case["actions"])


def all_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from all_strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from all_strings(v)


def with_first(**fields) -> list[dict]:
    rows = copy.deepcopy(raw_rows())
    rows[0].update(fields)
    return rows


def write_data(tmp_path, rows, name="reviews.json") -> Path:
    path = tmp_path / name
    path.write_text(
        rows if isinstance(rows, str) else json.dumps(rows, ensure_ascii=False), encoding="utf-8"
    )
    return path
