"""Gemini adapter — calls Google AI (Gemini) via plain HTTP (no SDK).

Follows the same pattern as anthropic.py: httpx, no new installs,
plain HTTP to the generateContent endpoint.

Key env var: GEMINI_API_KEY
Default model: gemini-1.5-flash (fast, low-cost)

Security:
- Key read from env at construction, stored in memory only, never logged.
- record_audit() called before every request (data leaves local machine).
- Blocked for confidential departments (is_external = True).
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any

import httpx

from ai.providers.base import ChatResult, LLMProvider, ProviderError

log = logging.getLogger(__name__)

_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
_DEFAULT_MODEL = "gemini-1.5-flash"


class GeminiProvider(LLMProvider):
    """LLMProvider that calls the Google AI (Gemini) generateContent API."""

    is_external = True  # data leaves the local machine

    def __init__(
        self,
        model: str = _DEFAULT_MODEL,
        api_key: str | None = None,
        timeout: float = 60.0,
    ) -> None:
        self._api_key = api_key or os.environ.get("GEMINI_API_KEY", "")
        self._model = model
        self._timeout = timeout

    @property
    def model(self) -> str:
        return self._model

    def health(self) -> bool:
        """Check reachability with a lightweight list models call."""
        if not self._api_key:
            return False
        try:
            r = httpx.get(
                f"{_API_BASE}?key={self._api_key}",
                timeout=5.0,
            )
            return r.status_code == 200
        except httpx.HTTPError:
            return False

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 2048,
        temperature: float = 0.2,
        dept: str | None = None,
    ) -> ChatResult:
        # Audit before the call — data leaves the local boundary
        self.record_audit("chat_message", "gemini", self._model)

        system, contents = _split_system(messages)
        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {
                "maxOutputTokens": max_tokens,
                "temperature": temperature,
            },
        }
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}

        url = f"{_API_BASE}/{self._model}:generateContent?key={self._api_key}"

        try:
            r = httpx.post(url, json=payload, timeout=self._timeout)
            r.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise ProviderError(_status_error(exc)) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"gemini unreachable: {exc}") from exc

        return _parse_response(r.json(), self._model)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _split_system(
    messages: list[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]]]:
    """Gemini uses systemInstruction at the top level, separate from contents."""
    system = ""
    rest = messages
    if messages and messages[0].get("role") == "system":
        system = messages[0].get("content") or ""
        rest = messages[1:]
    # Convert OpenAI-style messages to Gemini contents format
    contents: list[dict[str, Any]] = []
    for m in rest:
        role = m.get("role", "user")
        content = m.get("content", "")
        # Gemini roles: "user" or "model"
        gemini_role = "model" if role == "assistant" else "user"
        contents.append({"role": gemini_role, "parts": [{"text": content}]})
    return system, contents


def _parse_response(data: dict[str, Any], model: str) -> ChatResult:
    """Convert Gemini generateContent response to ChatResult."""
    try:
        candidate = data["candidates"][0]
        parts = candidate.get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        usage = data.get("usageMetadata", {})
        return ChatResult(
            text=text,
            tool_calls=[],
            usage={
                "in": usage.get("promptTokenCount", 0),
                "out": usage.get("candidatesTokenCount", 0),
            },
        )
    except (KeyError, IndexError, TypeError) as exc:
        raise ProviderError(f"gemini: unexpected response shape: {exc}") from exc


def _status_error(exc: httpx.HTTPStatusError) -> str:
    status = exc.response.status_code
    try:
        body = exc.response.json()
        msg = body.get("error", {}).get("message", "")
    except Exception:
        msg = exc.response.text[:200]
    if status == 401:
        return f"gemini: invalid API key ({msg})"
    if status == 429:
        return f"gemini: rate limit ({msg})"
    return f"gemini: HTTP {status} ({msg})"
