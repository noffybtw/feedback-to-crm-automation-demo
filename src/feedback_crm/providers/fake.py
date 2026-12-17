"""fake provider: deterministic replies wrapped in the key structure of a live CLI success envelope.

ENVELOPE follows tests/fixtures/captured/claude-cli-success.synthetic.json key by key (a contract
test compares key paths and types); every value is invented. `scripted` is the demo's default
responder: scripted analyses from data/fake-analysis.json and a summary built from the numbers.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path

from .base import Completion, completion

ENVELOPE = {
    "duration_api_ms": 0,
    "stop_reason": "end_turn",
    "session_id": "cccccccc-dddd-4eee-8fff-aaaaaaaaaaa1",
    "total_cost_usd": 0.0,
    "usage": {
        "input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "output_tokens": 0,
        "output_tokens_details": {"thinking_tokens": 0},
        "server_tool_use": {"web_search_requests": 0, "web_fetch_requests": 0},
        "service_tier": "standard",
        "cache_creation": {"ephemeral_1h_input_tokens": 0, "ephemeral_5m_input_tokens": 0},
        "inference_geo": "made-up-geo",
        "iterations": [
            {
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0},
                "type": "made-up-iteration",
            }
        ],
        "speed": "standard",
        "fallback_credit": None,
    },
    "modelUsage": {},
    "permission_denials": [],
    "terminal_reason": "completed",
    "fast_mode_state": "off",
    "fast_mode_disabled_reason": "made-up-reason",
    "subagent_stats": {
        "spawned": 0,
        "requested": {"background": 0, "foreground": 0, "unset": 0},
        "started_in_background": 0,
        "max_depth": 0,
        "spawned_by_subagents": 0,
        "completed": 0,
        "failed": 0,
        "killed": {"parent": 0, "user": 0, "system": 0},
        "refused": {"depth_limit": 0, "concurrency_limit": 0, "budget": 0},
        "by_type": {},
    },
    "safety_stops": 0,
    "is_error": False,
    "num_turns": 1,
    "subtype": "success",
    "api_error_status": None,
    "result": "",
    "ttft_ms": 0,
    "type": "result",
    "duration_ms": 0,
    "uuid": "cccccccc-dddd-4eee-8fff-aaaaaaaaaaa2",
    "ttft_stream_ms": 0,
    "time_to_request_ms": 0,
    "first_content_frame_ms": 0,
    "queued_turn_count": 0,
    "result_index": 0,
}


def model_usage_entry(model: str, input_tokens: int, output_tokens: int) -> dict:
    return {
        "inputTokens": input_tokens,
        "outputTokens": output_tokens,
        "cacheReadInputTokens": 0,
        "cacheCreationInputTokens": 0,
        "webSearchRequests": 0,
        "costUSD": 0.0,
        "contextWindow": 0,
        "maxOutputTokens": 0,
        "thinkingTokens": 0,
        "cacheCreationEphemeral5mInputTokens": 0,
        "cacheCreationEphemeral1hInputTokens": 0,
        "canonicalModel": model,
        "provider": "made-up-provider",
        "costBasis": "made-up-basis",
    }


def envelope(text: str, model: str, prompt: str = "") -> dict:
    env = copy.deepcopy(ENVELOPE)
    env["result"] = text
    env["usage"]["input_tokens"] = len(prompt.split())
    env["usage"]["output_tokens"] = len(text.split())
    env["modelUsage"] = {model: model_usage_entry(model, len(prompt.split()), len(text.split()))}
    return env


class FakeProvider:
    """Calls respond(prompt) and returns its text; cost 0, no process, no network."""

    name = "fake"

    def __init__(self, respond: Callable[[str], str], model: str = "fake-model"):
        self.respond = respond
        self.model = model
        self.calls: list[tuple[str, str]] = []

    def complete(self, prompt: str, kind: str = "call") -> Completion:
        self.calls.append((kind, prompt))
        return completion(envelope(self.respond(prompt), self.model, prompt), self.model)


# --- the demo's scripted model ----------------------------------------------------------------


def block_after(prompt: str, heading: str):
    """The JSON value after the last `heading` line of a prompt."""
    return json.loads(prompt.rsplit(f"\n{heading}\n", 1)[1])


def scripted_analysis(prompt: str, answers_file: Path) -> str:
    """The scripted analysis for every review id of the prompt that has one; others are left out
    (the validation then reports them missing, as it would for a real model)."""
    scripted = {
        a["id"]: a for a in json.loads(Path(answers_file).read_text(encoding="utf-8"))["analyses"]
    }
    ids = [row["id"] for row in block_after(prompt, "## Reviews")]
    return json.dumps({"analyses": [scripted[i] for i in ids if i in scripted]}, ensure_ascii=False)


def scripted_summary(prompt: str) -> str:
    """Three findings and up to three recommendations that quote only numbers of the payload."""
    data = block_after(prompt, "## Data")
    n, neg, pct = data["reviews"], data["negative"], data["negative_pct"]
    top = data["categories"][0]
    top_ids = [r["id"] for r in data["review_list"] if r["category"] == top["category"]]
    urgent = [c["id"] for c in data["urgent"]]
    risky = [r["id"] for r in data["review_list"] if r["risks"]]
    findings = [
        f"{neg} of {n} reviews are negative ({pct}%), most of them about {top['category']} "
        f"({', '.join(top_ids)}).",
        f"{len(urgent)} cases are urgent ({', '.join(urgent)}); churn or legal risk is in "
        f"{len(risky)} of them ({', '.join(risky)}).",
    ]
    recurring = data["recurring_problems"]
    if recurring:
        p = recurring[0]
        findings.append(f"The same problem came back: {p['topic']} ({', '.join(p['reviews'])}).")
    else:
        findings.append(f"The average rating is {data['average_rating']} of 5.")
    recs = [f"{p['team']} looks for the common cause of {p['topic']}." for p in recurring[:3]]
    while len(recs) < 2:
        recs.append(f"{data['default_team']} reviews the urgent cases with the team leads.")
    return json.dumps({"findings": findings, "recommendations": recs}, ensure_ascii=False)


def scripted(answers_file: Path) -> Callable[[str], str]:
    def respond(prompt: str) -> str:
        if prompt.startswith("# Task: review analysis"):
            return scripted_analysis(prompt, answers_file)
        if prompt.startswith("# Task: management summary"):
            return scripted_summary(prompt)
        return "unknown task"

    return respond
