"""OpenAI adapter — wraps Brain's existing OpenAI-compatible path.

Brain already supports api:* model names that route through OpenRouter (an
OpenAI-compatible relay).  This adapter exposes that path under the
LLMProvider contract so CHENG can use OpenAI or OpenRouter models with the
same interface as the other providers.

Key env var: OPENROUTER_API_KEY (or OPENAI_API_KEY for direct OpenAI)
Default base: https://openrouter.ai/api/v1 (matches Brain default)

Security:
- Key is read from env at construction time, never logged.
- record_audit() is called before every request (data leaves local machine).
- api:* model names are blocked when dept=='confidential' (OpenRouter relay).
"""
from __future__ import annotations

import logging
import os
from typing import Any

from ai.brain import Brain, OllamaUnavailable
from ai.providers.base import ChatResult, LLMProvider, ModelBlockedError, ProviderError
from ai.providers.ollama import _brain_msg_to_result

log = logging.getLogger(__name__)

_DEFAULT_BASE = "https://openrouter.ai/api/v1"
_DEFAULT_MODEL = "api:openai/gpt-4o-mini"


class OpenAIProvider(LLMProvider):
    """LLMProvider that calls OpenAI or an OpenAI-compatible endpoint via Brain."""

    is_external = True  # data leaves the local machine

    def __init__(
        self,
        brain: Brain,
        model: str | None = None,
        api_key: str | None = None,
        api_base: str | None = None,
    ) -> None:
        self._brain = brain
        # Allow override; fall back to env or Brain's own values.
        # Key must never be logged.
        key = api_key or os.environ.get("OPENROUTER_API_KEY") or os.environ.get("OPENAI_API_KEY")
        if key:
            self._brain.api_key = key
        if api_base:
            self._brain.api_base = api_base
        if model:
            self._brain.model = model
        # Ensure the model has the api: prefix required by Brain's remote path.
        if not self._brain.model.startswith("api:"):
            self._brain.model = "api:" + self._brain.model

    @property
    def model(self) -> str:
        return self._brain.model

    def health(self) -> bool:
        return self._brain.is_available()

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 2048,
        temperature: float = 0.2,
        dept: str | None = None,
    ) -> ChatResult:
        # Policy: api:* blocked for confidential dept (OpenRouter relay sees the prompt).
        self.check_dept_policy(self._brain.model, dept)

        # Audit before sending data outside the boundary.
        self.record_audit("chat_message", "openai_compatible", self._brain.model)

        original_temp = self._brain.temperature
        self._brain.temperature = temperature
        try:
            msg = self._brain._chat(messages, use_tools=tools is not None, tools=tools)
        except OllamaUnavailable as exc:
            raise ProviderError(str(exc)) from exc
        finally:
            self._brain.temperature = original_temp

        return _brain_msg_to_result(msg, self._brain)
