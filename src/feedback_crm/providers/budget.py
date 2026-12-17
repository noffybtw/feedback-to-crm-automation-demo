"""Hard cap on live calls: one line per counted call in a counter file, counted under a lock."""

from __future__ import annotations

import datetime as dt
import fcntl
import json
from collections.abc import Callable
from pathlib import Path

from .base import BudgetExceeded

HARD_CAP = 12  # docs/LIVE.md: 5 full runs x 2 calls (analysis + summary) + 2 spare for retries


def utc_now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


class CallBudget:
    """Refuses call N+1 of a cap of N. Every attempt counts, retries included.

    Count and append happen under one exclusive `flock`, so two processes on one counter file
    cannot both take the last slot.
    """

    def __init__(self, path: Path, cap: int, now: Callable[[], str] = utc_now):
        if isinstance(cap, bool) or not isinstance(cap, int) or not 0 <= cap <= HARD_CAP:
            raise ValueError(f"cap must be between 0 and {HARD_CAP}, got {cap!r}")
        self.path = Path(path)
        self.cap = cap
        self.now = now

    def used(self) -> int:
        if not self.path.is_file():
            return 0
        return sum(1 for x in self.path.read_text(encoding="utf-8").splitlines() if x.strip())

    def spend(self, kind: str, model: str) -> int:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a+", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                fh.seek(0)
                used = sum(1 for line in fh if line.strip())
                if used >= self.cap:
                    raise BudgetExceeded(f"live-call cap {self.cap} reached ({used} counted calls)")
                n = used + 1
                fh.seek(0, 2)
                entry = {"n": n, "kind": kind, "model": model, "ts": self.now()}
                fh.write(json.dumps(entry, sort_keys=True) + "\n")
                fh.flush()
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
        return n
