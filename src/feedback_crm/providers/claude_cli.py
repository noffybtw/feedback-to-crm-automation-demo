"""claude-cli provider: one `claude -p` process per call (CONVENTIONS 5.1).

Flags as confirmed with `claude --help` (claude CLI 2.1.299): no tools, no MCP servers, no
settings files, no CLAUDE.md / skills / plugins / hooks, no slash commands, no session file. The
prompt goes on stdin and every call runs in a fresh empty temp directory (left in place). Each
attempt is counted in the budget before the process starts. A timeout or an unreadable reply gets
one retry (counted too); an error envelope or a binary that cannot start stops (ProviderDown)
without a retry. The paid-API and cloud auth variables (OTHER_AUTH) are removed from the child
environment, and the command line refuses to start when one is set: subscription login only.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Callable
from typing import Any

from .base import Completion, ProviderDown, ProviderError, completion, read_envelope
from .budget import CallBudget

MODEL = "claude-sonnet-5-5"
OTHER_AUTH = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
)
BASE_ARGS = (
    "-p",
    "--output-format",
    "json",
    "--tools",
    "",
    "--strict-mcp-config",
    "--mcp-config",
    '{"mcpServers":{}}',
    "--restricted",
    "--safe-mode",
    "--disable-slash-commands",
    "--no-session-persistence",
)


def default_runner(*args, **kwargs):
    """subprocess.run, looked up per call (tests replace this name to forbid real processes)."""
    return subprocess.run(*args, **kwargs)


def child_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in OTHER_AUTH}


def other_auth_set() -> list[str]:
    """Names of OTHER_AUTH that are set in this environment (values never read out)."""
    return [k for k in OTHER_AUTH if k in os.environ]


class ClaudeCliProvider:
    name = "claude-cli"

    def __init__(
        self,
        budget: CallBudget,
        model: str = MODEL,
        timeout_s: float = 300,
        executable: str = "claude",
        runner: Callable[..., Any] | None = None,
        workdir_factory: Callable[[], str] = lambda: tempfile.mkdtemp(prefix="feedback-crm-cli-"),
    ):
        self.budget = budget
        self.model = model
        self.timeout_s = timeout_s
        self.executable = executable
        self.runner = runner
        self.workdir_factory = workdir_factory

    def argv(self) -> list[str]:
        return [self.executable, *BASE_ARGS, "--model", self.model]

    def _attempt(self, prompt: str, kind: str) -> Completion | None:
        self.budget.spend(kind, self.model)
        run = self.runner or default_runner
        try:
            proc = run(
                self.argv(),
                input=prompt,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_s,
                cwd=self.workdir_factory(),
                env=child_env(),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return None
        except OSError as exc:
            raise ProviderDown(f"cannot start {self.executable!r}: {type(exc).__name__}") from None
        try:
            env = read_envelope(proc.stdout)
        except (ValueError, TypeError, RecursionError):
            return None
        return completion(env, self.model)

    def complete(self, prompt: str, kind: str = "call") -> Completion:
        """One call; one retry only on timeout or empty/invalid JSON. Both count toward the cap."""
        done = self._attempt(prompt, kind)
        if done is None:
            done = self._attempt(prompt, f"{kind}-retry")
        if done is None:
            raise ProviderError(f"the claude CLI gave no valid JSON result twice ({kind})")
        return done
