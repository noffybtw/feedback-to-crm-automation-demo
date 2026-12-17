from __future__ import annotations

import fcntl
import json
import subprocess
import sys
import threading
import time

import pytest

from feedback_crm.providers import HARD_CAP, BudgetExceeded, CallBudget

RACER = """
import sys, time
from pathlib import Path
from feedback_crm.providers import BudgetExceeded, CallBudget
ready, go, path = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
budget = CallBudget(path, 12)
ready.write_text("ok")
while not go.exists():
    time.sleep(0.001)
taken = 0
for _ in range(12):
    try:
        budget.spend("call", "m")
        taken += 1
    except BudgetExceeded:
        break
print(taken)
"""


def test_counts_persist_and_the_cap_holds(tmp_path):
    path = tmp_path / "run" / "calls.jsonl"
    assert CallBudget(path, 2).spend("analysis", "m") == 1
    assert CallBudget(path, 2).spend("analysis-retry", "m") == 2
    with pytest.raises(BudgetExceeded):
        CallBudget(path, 2).spend("summary", "m")
    rows = [json.loads(x) for x in path.read_text().splitlines()]
    assert [r["n"] for r in rows] == [1, 2] and all(r["ts"].endswith("+00:00") for r in rows)


def test_the_cap_has_a_hard_upper_bound_of_twelve():
    assert HARD_CAP == 12
    for bad in (13, -1, True, "12"):
        with pytest.raises(ValueError):
            CallBudget("x.jsonl", bad)


def test_two_processes_never_take_more_than_the_cap(tmp_path):
    """Ready barrier: both racers import first, then start together on one counter file."""
    path = tmp_path / "calls.jsonl"
    go = tmp_path / "go"
    procs, readies = [], []
    for i in range(2):
        ready = tmp_path / f"ready{i}"
        readies.append(ready)
        procs.append(
            subprocess.Popen(
                [sys.executable, "-c", RACER, str(ready), str(go), str(path)],
                stdout=subprocess.PIPE,
                text=True,
            )
        )
    deadline = time.monotonic() + 60
    while not all(r.exists() for r in readies) and time.monotonic() < deadline:
        time.sleep(0.01)
    go.write_text("go")
    taken = [int(p.communicate(timeout=60)[0]) for p in procs]
    assert sum(taken) == 12
    rows = [json.loads(x) for x in path.read_text().splitlines()]
    assert [r["n"] for r in rows] == list(range(1, 13))


def test_spend_waits_for_the_lock_on_the_counter_file(tmp_path):
    """Deterministic lock check: while another holder has the flock, spend() must not count."""
    path = tmp_path / "calls.jsonl"
    path.write_text("")
    taken = []
    with path.open("a+") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        worker = threading.Thread(
            target=lambda: taken.append(CallBudget(path, 12).spend("call", "m"))
        )
        worker.start()
        worker.join(timeout=1.0)
        assert worker.is_alive() and taken == [] and path.read_text() == ""
        fcntl.flock(holder, fcntl.LOCK_UN)
    worker.join(timeout=30)
    assert taken == [1]
