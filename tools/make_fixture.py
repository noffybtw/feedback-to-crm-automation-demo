"""Writes tests/fixtures/captured/claude-cli-success.synthetic.json: the fake ENVELOPE (keys
of a live success envelope) with invented values in the counters a live call fills."""

import copy
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from feedback_crm.providers.fake import ENVELOPE, model_usage_entry  # noqa: E402

env = copy.deepcopy(ENVELOPE)
env.update(
    duration_api_ms=2345,
    total_cost_usd=0.0123,
    num_turns=1,
    ttft_ms=812,
    duration_ms=2468,
    ttft_stream_ms=820,
    time_to_request_ms=41,
    first_content_frame_ms=833,
    result='{"ok": true}',
)
u = env["usage"]
u.update(
    input_tokens=11, cache_creation_input_tokens=321, cache_read_input_tokens=4321, output_tokens=5
)
u["cache_creation"]["ephemeral_1h_input_tokens"] = 321
it = u["iterations"][0]
it.update(
    input_tokens=11, output_tokens=5, cache_read_input_tokens=4321, cache_creation_input_tokens=321
)
it["cache_creation"]["ephemeral_1h_input_tokens"] = 321
m = model_usage_entry("claude-sonnet-5-5", 11, 5)
m.update(
    cacheReadInputTokens=4321,
    cacheCreationInputTokens=321,
    costUSD=0.0123,
    contextWindow=200000,
    maxOutputTokens=32000,
    cacheCreationEphemeral1hInputTokens=321,
    provider="made-up",
    costBasis="made",
)
env["modelUsage"] = {"claude-sonnet-5-5": m}
out = (
    Path(__file__).resolve().parents[1]
    / "tests"
    / "fixtures"
    / "captured"
    / "claude-cli-success.synthetic.json"
)
out.write_text(json.dumps(env, indent=2) + "\n", encoding="utf-8")
print(out.name)
