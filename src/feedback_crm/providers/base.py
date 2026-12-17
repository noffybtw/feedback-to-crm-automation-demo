"""Provider types, stop errors, envelope reading and the scrub applied to every live record."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol


class ProviderError(RuntimeError):
    """One call gave no usable reply (timeout or unreadable output, after the retry)."""


class ProviderDown(ProviderError):
    """The CLI cannot start or answered with an error envelope; more calls would be wasted."""


class BudgetExceeded(ProviderError):
    """The live-call cap is used up; the call was not made."""


@dataclass(frozen=True)
class Completion:
    text: str
    requested_model: str
    reported_model: str
    cost_usd: float | None
    duration_ms: int | None
    envelope: dict[str, Any] = field(default_factory=dict)
    model_costs_usd: dict[str, float] = field(default_factory=dict)


class Provider(Protocol):
    name: str
    model: str

    def complete(self, prompt: str, kind: str = "call") -> Completion: ...


# Fixed placeholders for the two per-call ids of the CLI envelope (CONVENTIONS 5.3).
SESSION_PLACEHOLDER = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeee1"
UUID_PLACEHOLDER = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeee2"
EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
EMAIL_PLACEHOLDER = "<email>"


def mask_emails(text: str) -> str:
    """Every e-mail address becomes <email>: the CLI can pass the account address to the model."""
    return EMAIL.sub(EMAIL_PLACEHOLDER, text)


def scrub(value: Any) -> Any:
    """Copy of value with session_id / uuid replaced and every e-mail masked, at any depth."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k == "session_id" and isinstance(v, str):
                out[k] = SESSION_PLACEHOLDER
            elif k == "uuid" and isinstance(v, str):
                out[k] = UUID_PLACEHOLDER
            else:
                out[mask_emails(k) if isinstance(k, str) else k] = scrub(v)
        return out
    if isinstance(value, list | tuple):
        return [scrub(v) for v in value]
    if isinstance(value, str):
        return mask_emails(value)
    return value


def append_row(path: Path, row: dict) -> None:
    """The only way live rows reach disk: scrubbed first, one JSON object per line."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(scrub(row), ensure_ascii=False, sort_keys=True) + "\n")


def write_json(path: Path, value: Any) -> None:
    """A whole scrubbed JSON file (live run records)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(scrub(value), ensure_ascii=False, indent=2, sort_keys=True)
    path.write_text(text + "\n", encoding="utf-8")


def read_rows(path: Path) -> list[dict]:
    path = Path(path)
    if not path.is_file():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def read_envelope(stdout: str) -> dict:
    """The result envelope as a dict; ValueError when stdout is not one, ProviderDown when it is
    an error envelope (checked before the result text, so `result: null` stops too).

    `is_error` decides success: a captured auth failure has `subtype: "success"` and
    `is_error: true`.
    """
    data = json.loads(stdout)
    if not isinstance(data, dict) or data.get("type") != "result":
        raise ValueError("not a claude CLI result envelope")
    if data.get("is_error") is True:
        raise ProviderDown("the claude CLI returned an error envelope (is_error is true)")
    if not isinstance(data.get("result"), str) or not isinstance(data.get("is_error"), bool):
        raise ValueError("result envelope without result text or is_error flag")
    return data


def reported_model(envelope: dict, requested: str) -> str:
    """Model that answered, from `modelUsage`; the requested one when it is listed or the map is
    empty (a failed call has an empty `modelUsage`)."""
    usage = envelope.get("modelUsage")
    if not isinstance(usage, dict) or not usage or requested in usage:
        return requested
    return ",".join(sorted(str(k) for k in usage))


def _usd(value) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def call_cost(envelope: dict) -> float | None:
    """total_cost_usd of the call: every model the CLI used (API-equivalent, not money paid)."""
    return _usd(envelope.get("total_cost_usd"))


def model_costs(envelope: dict) -> dict[str, float]:
    """costUSD per model of `modelUsage`, stored next to the call cost."""
    usage = envelope.get("modelUsage")
    if not isinstance(usage, dict):
        return {}
    costs = {}
    for model, row in usage.items():
        cost = _usd(row.get("costUSD")) if isinstance(row, dict) else None
        if cost is not None:
            costs[str(model)] = cost
    return costs


def completion(envelope: dict, requested: str) -> Completion:
    model = reported_model(envelope, requested)
    duration = envelope.get("duration_ms")
    return Completion(
        text=envelope["result"],
        requested_model=requested,
        reported_model=model,
        cost_usd=call_cost(envelope),
        duration_ms=int(duration) if isinstance(duration, int | float) else None,
        envelope=envelope,
        model_costs_usd=model_costs(envelope),
    )
