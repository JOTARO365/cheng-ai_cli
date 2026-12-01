"""Anthropic adapter — calls the Anthropic Messages API directly via plain HTTP.

WHY plain HTTP instead of the anthropic SDK: the SDK is not installed and the
task spec says to use existing deps (httpx) rather than adding new ones.

Key env var: ANTHROPIC_API_KEY
Default model: claude-3-5-haiku-20241022 (fast, low-cost)

Security:
- Key is read from env at construction time and stored in memory only.
- It is NEVER written to any log or file.
- record_audit() is called before every request so the audit trail shows what
  data class was sent outside the local boundary.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any

import httpx

from ai.providers.base import ChatResult, LLMProvider, ProviderError

log = logging.getLogger(__name__)

_API_URL = "https://api.anthropic.com/v1/messages"
_API_VERSION = "2023-06-01"
_DEFAULT_MODEL = "claude-3-5-haiku-20241022"


class AnthropicProvider(LLMProvider):
    """LLMProvider that calls the Anthropic Messages API."""

    is_external = True  # data leaves the local machine

    def __init__(
        self,
        model: str = _DEFAULT_MODEL,
        api_key: str | None = None,
        timeout: float = 60.0,
    ) -> None:
        # Read key from env if not passed explicitly.
        # We never log or write the key anywhere.
        self._api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        self._model = model
        self._timeout = timeout

    @property
    def model(self) -> str:
        return self._model

    def health(self) -> bool:
        """Check reachability with a lightweight models list call."""
        if not self._api_key:
            return False
        try:
            r = httpx.get(
                "https://api.anthropic.com/v1/models",
                headers=self._headers(),
                timeout=5.0,
            )
            return r.status_code == 200
        except httpx.HTTPError:
            return False

    def _headers(self) -> dict[str, str]:
        # Authorization header — NEVER logged (the caller must not log this dict).
        return {
            "x-api-key": self._api_key,
            "anthropic-version": _API_VERSION,
            "content-type": "application/json",
        }

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 2048,
        temperature: float = 0.2,
        dept: str | None = None,
    ) -> ChatResult:
        # Audit: record that we're sending data to Anthropic BEFORE the call.
        self.record_audit("chat_message", "anthropic", self._model)

        system, user_messages = _split_system(messages)
        payload: dict[str, Any] = {
            "model": self._model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": user_messages,
        }
        if system:
            payload["system"] = system
        if tools:
            payload["tools"] = _convert_tools_to_anthropic(tools)

        try:
            r = httpx.post(
                _API_URL,
                json=payload,
                headers=self._headers(),
                timeout=self._timeout,
            )
            r.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise ProviderError(_status_error(exc)) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"anthropic unreachable: {exc}") from exc

        return _parse_response(r.json())


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _split_system(
    messages: list[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]]]:
    """Anthropic puts the system prompt in a top-level field, not in messages[]."""
    if messages and messages[0].get("role") == "system":
        return (messages[0].get("content") or ""), messages[1:]
    return "", messages


def _convert_tools_to_anthropic(
    tools: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Translate OpenAI-style tool specs to Anthropic format."""
    out = []
    for t in tools:
        fn = t.get("function") or t
        out.append({
            "name": fn.get("name", ""),
            "description": fn.get("description", ""),
            "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
        })
    return out


def _parse_response(data: dict[str, Any]) -> ChatResult:
    text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    for block in data.get("content") or []:
        if block.get("type") == "text":
            text_parts.append(block.get("text") or "")
        elif block.get("type") == "tool_use":
            tool_calls.append({
                "name": block.get("name", ""),
                "arguments": block.get("input") or {},
            })
    usage_raw = data.get("usage") or {}
    usage = {
        "in": int(usage_raw.get("input_tokens", 0)),
        "out": int(usage_raw.get("output_tokens", 0)),
    }
    return ChatResult(text="".join(text_parts), tool_calls=tool_calls, usage=usage)


def _status_error(exc: httpx.HTTPStatusError) -> str:
    # Safe error message — no auth headers included.
    code = exc.response.status_code
    hints = {
        401: "bad/missing ANTHROPIC_API_KEY",
        429: "rate limited",
        529: "anthropic overloaded",
    }
    hint = hints.get(code, "")
    return f"anthropic API error {code}{' — ' + hint if hint else ''}"
