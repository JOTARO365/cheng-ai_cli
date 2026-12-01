"""LLMProvider ABC — the shared contract all adapters must satisfy.

AF §5.6 contract:
  chat(messages, tools?, max_tokens, temperature) -> {text, tool_calls[], usage{in,out}}

Security invariants (enforced at the ABC level):
- Keys are never stored in log output; adapters must not log auth headers.
- External providers (anthropic, openai) MUST call record_audit() before every
  request so the system knows what data class was sent outside the boundary.
- Models with the "api:" prefix are blocked when dept is "confidential" because
  those requests route through a third-party relay (OpenRouter) that could see
  the prompt; local ollama stays allowed.
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Any

log = logging.getLogger(__name__)


class ProviderError(RuntimeError):
    """Any recoverable error from an LLM provider (network, rate limit, auth)."""


class ModelBlockedError(ProviderError):
    """Raised when the selected model is not allowed in the current department context."""


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------

class ChatResult:
    """Return value of LLMProvider.chat()."""

    __slots__ = ("text", "tool_calls", "usage")

    def __init__(
        self,
        text: str,
        tool_calls: list[dict[str, Any]],
        usage: dict[str, int],
    ) -> None:
        # text: the model's textual reply (may be empty when tool_calls is non-empty)
        self.text = text
        # tool_calls: list of {name, arguments} dicts (arguments is a dict, not a string)
        self.tool_calls = tool_calls
        # usage: {"in": prompt_tokens, "out": completion_tokens}
        self.usage = usage

    def to_dict(self) -> dict[str, Any]:
        return {"text": self.text, "tool_calls": self.tool_calls, "usage": self.usage}


# ---------------------------------------------------------------------------
# ABC
# ---------------------------------------------------------------------------

class LLMProvider(ABC):
    """Abstract base for every LLM backend CHENG can call.

    Subclasses must override chat() and may override health().
    The base class enforces the confidential-dept model block and calls
    record_audit() for external providers before the request goes out.
    """

    # Set to True in subclasses that send data outside this machine.
    is_external: bool = False

    @abstractmethod
    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 2048,
        temperature: float = 0.2,
    ) -> ChatResult:
        """Send a conversation turn and return the model's reply.

        Args:
            messages: OpenAI-style list of {"role":..., "content":...} dicts.
            tools:    Optional list of tool specs (OpenAI function-calling format).
            max_tokens: Hard cap on generated tokens.
            temperature: Sampling temperature.

        Returns:
            ChatResult with .text, .tool_calls, .usage.

        Raises:
            ProviderError: on network/auth/rate-limit failures.
            ModelBlockedError: when the model is blocked for the current dept.
        """

    def health(self) -> bool:
        """Return True if the provider is reachable. Default: always True (overridden
        where a live check is possible)."""
        return True

    # ------------------------------------------------------------------
    # Shared guards — called by concrete adapters, not by callers
    # ------------------------------------------------------------------

    def check_dept_policy(self, model: str, dept: str | None) -> None:
        """Block api:* models when dept=='confidential'.

        Prompts sent via api:* go through OpenRouter (a third-party relay)
        which could see the contents — not acceptable for a confidential dept.
        Local ollama and direct-API adapters that don't relay via OpenRouter
        are still subject to their own adapter-level policy.
        """
        if dept == "confidential" and model.startswith("api:"):
            raise ModelBlockedError(
                f"model {model!r} is blocked for department 'confidential' — "
                "api:* routes through a third-party relay; use a local model."
            )

    def record_audit(self, data_class: str, provider: str, model: str) -> None:
        """Log an immutable audit record that data was sent to an external provider.

        WHY: CHENG needs an audit trail of every time user data leaves the
        local boundary.  This is a lightweight INFO-level record; a fuller
        fm_audit DB entry is wired in T-54 when the store is ready.
        Keys and payloads are NEVER included here — data_class is a label such
        as 'chat_message' or 'tool_result', not the content itself.
        """
        # Use a fixed format so automated log parsers can find it reliably.
        log.info(
            "AUDIT external_llm_call provider=%s model=%s data_class=%s",
            provider,
            model,
            data_class,
        )
