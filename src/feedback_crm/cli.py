"""Command line: `python -m feedback_crm demo` runs offline with the fake provider.

Subcommands: demo (the five steps), live (part 2: N full runs on the claude CLI, capped),
live-report (numbers of the live runs). Exit 0 = done, 1 = provider stop, 2 = bad input.
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import date
from pathlib import Path

from . import demo, live, routing
from .providers import HARD_CAP, CallBudget, ClaudeCliProvider, FakeProvider, ReplayProvider
from .providers.claude_cli import other_auth_set
from .providers.fake import scripted

MODEL = "claude-sonnet-5-5"


def iso_day(text: str) -> date:
    if not demo.valid_day(text):
        raise argparse.ArgumentTypeError(f"a date YYYY-MM-DD, not {text!r}")
    day = date.fromisoformat(text)
    if not demo.FIRST_DAY <= day <= demo.LAST_DAY:
        raise argparse.ArgumentTypeError(
            f"a date between {demo.FIRST_DAY} and {demo.LAST_DAY}, not {text!r}"
        )
    return day


def model_name(text: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9._:\[\]-]{1,80}", text):
        raise argparse.ArgumentTypeError(
            f"model name of letters, digits and . _ : - [ ] only, not {text!r}"
        )
    return text


def budget_cap(text: str) -> int:
    try:
        cap = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"a whole number, not {text!r}") from None
    if not 0 <= cap <= HARD_CAP:
        raise argparse.ArgumentTypeError(f"between 0 and {HARD_CAP}, not {cap}")
    return cap


def make_provider(args):
    if args.provider == "fake":
        return FakeProvider(scripted(demo.FAKE_ANSWERS), model="fake-model")
    if args.provider == "replay":
        if args.recordings is None:
            raise ValueError("--provider replay needs --recordings <envelopes.jsonl>")
        return ReplayProvider(args.recordings, args.model, args.run)
    return ClaudeCliProvider(CallBudget(args.calls, args.budget), args.model)


def common(p, default_out: str) -> None:
    p.add_argument("--data", type=Path, default=demo.DATA_FILE, help="reviews (JSON)")
    p.add_argument("--config", type=Path, default=routing.CONFIG_FILE, help="routing rules (JSON)")
    p.add_argument("--today", type=iso_day, default=demo.DEMO_DAY, help="run day YYYY-MM-DD")
    p.add_argument("--out", default=default_out, help=f"output folder (default {default_out})")
    p.add_argument("--model", type=model_name, default=MODEL)
    p.add_argument(
        "--calls", type=Path, default=Path("results/live/calls.jsonl"), help="live-call counter"
    )
    p.add_argument(
        "--budget", type=budget_cap, default=0, help=f"live-call cap, 0-{HARD_CAP} (default 0)"
    )


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    parser = argparse.ArgumentParser(prog="feedback_crm")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("demo", help="the five steps, offline with the fake provider by default")
    common(p, "out")
    p.add_argument("--provider", default="fake", choices=["fake", "replay", "claude-cli"])
    p.add_argument("--recordings", type=Path, help="envelopes.jsonl of a live batch (replay)")
    p.add_argument("--run", type=int, help="replay only this run of the batch")
    p.add_argument("--cache", type=Path, help="cached analysis used for rejected items")
    p.add_argument("--record", action="store_true", help="save a valid analysis to --cache")
    p = sub.add_parser("live", help="part 2: N full runs on the claude CLI (2 counted calls each)")
    common(p, "results/live")
    p.add_argument("--runs", type=int, default=5, choices=range(1, 7), metavar="1-6")
    p = sub.add_parser("live-report", help="numbers of the live runs in a folder")
    p.add_argument("--out", type=Path, default=Path("results/live"))
    p.add_argument("--calls", type=Path, default=Path("results/live/calls.jsonl"))
    args = parser.parse_args(argv)

    if args.command == "live-report":
        s = live.write_summary(args.out, args.calls)
        print(live.summary_markdown(s), end="")
        return 0
    if not str(args.out).strip():
        parser.error("--out needs a folder name")
    if args.command == "live" or args.provider == "claude-cli":
        found = other_auth_set()
        if found:
            print(f"ERROR: {', '.join(found)} set: refusing, subscription login only")
            return 2
    if args.command == "live":
        provider = ClaudeCliProvider(CallBudget(args.calls, args.budget), args.model)
        try:
            code, message = live.run_batch(
                args.runs, provider, args.data, args.config, args.today, args.out
            )
        except ValueError as exc:
            print(f"ERROR: {exc}")
            return 2
        print(f"live: {message}; counted calls {CallBudget(args.calls, args.budget).used()}")
        return code
    if args.record and args.cache is None:
        parser.error("--record needs --cache")
    try:
        provider = make_provider(args)
    except ValueError as exc:
        print(f"ERROR: {exc}")
        return 2
    return demo.main(args, provider, argv[1:])
