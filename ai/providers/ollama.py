"""Ollama adapter — wraps the existing Brain for CHENG's LLMProvider contract.

WHY wrap Brain instead of calling Ollama directly: Brain already has retry
logic, context compaction, and language-guard.  We delegate to it rather
than duplicating those behaviours.  The adapter is local-only (is_external=False)
so no audit record is needed and api:* model blocks still apply.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from ai.brain import Brain, OllamaUnavailable
from ai.providers.base import ChatResult, LLMProvider, ModelBlockedError, ProviderError

log = logging.getLogger(__name__)


class OllamaProvider(LLMProvider):
    """LLMProvider backed by the local Ollama (or OpenRouter via Brain's api: path)."""

    is_external = False  # local by default; flips to True when model is "api:"

    def __init__(self, brain: Brain) -> None:
        # We hold a reference to Brain; we do NOT own its lifecycle.
        self._brain = brain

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
        # Policy: block api:* when dept is confidential.
        # (api: routes through OpenRouter — a third-party relay.)
        self.check_dept_policy(self._brain.model, dept)

        # Temporarily override temperature so each call is independent.
        original_temp = self._brain.temperature
        self._brain.temperature = temperature
        try:
            msg = self._brain._chat(messages, use_tools=tools is not None, tools=tools)
        except OllamaUnavailable as exc:
            raise ProviderError(str(exc)) from exc
        finally:
            self._brain.temperature = original_temp

        return _brain_msg_to_result(msg, self._brain)


def _brain_msg_to_result(msg: dict[str, Any], brain: Brain) -> ChatResult:
    """Convert a Brain _chat() return value to a ChatResult."""
    text = (msg.get("content") or "").strip()
    raw_calls = msg.get("tool_calls") or []
    tool_calls = []
    for tc in raw_calls:
        fn = tc.get("function") or {}
        name = fn.get("name", "")
        args = fn.get("arguments")
        # Brain may return arguments as a JSON string or a dict depending on path.
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except (ValueError, TypeError):
                args = {}
        tool_calls.append({"name": name, "arguments": args or {}})
    usage = {
        "in": int(brain.last_usage.get("prompt_tokens", 0)),
        "out": int(brain.last_usage.get("completion_tokens", 0)),
    }
    return ChatResult(text=text, tool_calls=tool_calls, usage=usage)
