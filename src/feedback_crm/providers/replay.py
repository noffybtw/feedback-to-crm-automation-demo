"""replay provider: answers from recorded rows keyed by hash(model, prompt); a miss fails loudly."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .base import Completion, ProviderError, completion, read_rows


class ReplayMiss(ProviderError):
    """No recording for this (model, prompt); never falls back to a live call."""


def recording_key(model: str, prompt: str) -> str:
    blob = json.dumps([model, prompt], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class ReplayProvider:
    """Reads the `envelopes.jsonl` rows a live run wrote (`key`, `model`, `envelope`)."""

    name = "replay"

    def __init__(self, rows_file: Path, model: str, run: int | None = None):
        self.rows_file = Path(rows_file)
        self.model = model
        rows = [r for r in read_rows(self.rows_file) if run is None or r.get("run") == run]
        # The first recording of a prompt hash wins (the runs of one batch share their prompts).
        self.rows: dict = {}
        for r in rows:
            self.rows.setdefault(r.get("prompt_hash"), r)

    def complete(self, prompt: str, kind: str = "call") -> Completion:
        row = self.rows.get(recording_key(self.model, prompt))
        if row is None:
            raise ReplayMiss(f"no recording for this {kind} prompt in {self.rows_file.name}")
        return completion(row["envelope"], self.model)
