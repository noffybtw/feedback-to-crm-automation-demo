"""LLM providers: fake (default), replay, claude-cli (CONVENTIONS 5.1)."""

from __future__ import annotations

from .base import (
    BudgetExceeded,
    Completion,
    Provider,
    ProviderDown,
    ProviderError,
    append_row,
    read_envelope,
    scrub,
)
from .budget import HARD_CAP, CallBudget
from .claude_cli import ClaudeCliProvider
from .fake import FakeProvider
from .replay import ReplayMiss, ReplayProvider, recording_key

__all__ = [
    "HARD_CAP",
    "BudgetExceeded",
    "CallBudget",
    "ClaudeCliProvider",
    "Completion",
    "FakeProvider",
    "Provider",
    "ProviderDown",
    "ProviderError",
    "ReplayMiss",
    "ReplayProvider",
    "append_row",
    "read_envelope",
    "recording_key",
    "scrub",
]
