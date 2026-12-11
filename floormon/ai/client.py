"""The two calls the system makes to a provider: list its models, ask for a reply.

Plain HTTP (httpx), like the adapters in ai/providers.  Redirects are never
followed, local servers are reached without any proxy, keys travel in headers
(never in the address), and neither keys nor texts are logged.
"""
from __future__ import annotations

import logging
import re
from typing import Any

import httpx

from floormon.ai import agy_cli, codex_cli
from floormon.ai.catalogue import Spec

log = logging.getLogger(__name__)

LIST_TIMEOUT_SEC = 8.0
ASK_TIMEOUT_SEC = 120.0
MODELS_MAX = 500
TEXT_MAX = 20_000

ANTHROPIC_VERSION = "2026-10-21"
# These may decline a request; the server can answer with a fallback model instead.
_ANTHROPIC_FALLBACK_MODELS = frozenset({
    "claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5",
    "claude-sonnet-5-5"})
_ANTHROPIC_FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Room for a model that thinks before it answers.
_MAX_TOKENS = {"anthropic": 16000, "openai": 4000, "gemini": 4000, "deepseek": 4000,
               "ollama": 2048, "openai_local": 2048}
# Thinking counts against the limit: more room when an effort is asked for.
_EFFORT_TOKENS = 16000
# Some local models write their reasoning into the answer between these tags.
_THINKING = re.compile(r"<think>.*?(</think>|$)", re.DOTALL)

_STATUS_CODES = {400: "request_refused", 401: "auth_failed", 402: "billing",
                 403: "forbidden_by_provider", 404: "not_found", 429: "rate_limited"}


class ClientError(Exception):
    """*code* is safe to show and has a translation."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _headers(spec: Spec, key: str) -> dict[str, str]:
    if spec.id == "anthropic":
        return {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION}
    if spec.id == "gemini":
        return {"x-goog-api-key": key}
    return {"Authorization": f"Bearer {key}"} if key else {}


def _call(method: str, spec: Spec, url: str, headers: dict, **kwargs: Any) -> Any:
    """The JSON object of a successful reply."""
    send = httpx.get if method == "get" else httpx.post
    try:
        reply = send(url, headers=headers, follow_redirects=False,
                     trust_env=spec.kind != "local",      # no proxy for our own network
                     **kwargs)
    except httpx.TimeoutException:
        raise ClientError("timeout") from None
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError, ValueError, OSError) as exc:
        log.warning("ai: %s unreachable: %s", spec.id, type(exc).__name__)
        raise ClientError("unreachable") from None
    status = reply.status_code
    if status != 200:
        log.warning("ai: %s answered HTTP %s", spec.id, status)
        if status in _STATUS_CODES:
            raise ClientError(_STATUS_CODES[status])
        raise ClientError("provider_error" if status >= 500 else "request_refused")
    try:
        data = reply.json()
    except ValueError:
        raise ClientError("bad_response") from None
    if not isinstance(data, dict):
        raise ClientError("bad_response")
    return data


def list_models(spec: Spec, key: str, base_url: str) -> list[str]:
    """The model names the provider offers.  Proves the key and address work."""
    base = base_url.rstrip("/")
    url, params = f"{base}/models", {}
    if spec.id == "ollama":
        url = f"{base}/api/tags"
    elif spec.id == "anthropic":
        params = {"limit": 100}
    elif spec.id == "gemini":
        params = {"pageSize": 200}
    extra = {"params": params} if params else {}
    data = _call("get", spec, url, _headers(spec, key), timeout=LIST_TIMEOUT_SEC, **extra)
    try:
        if spec.id == "ollama":
            names = [m["name"] for m in data["models"]]
        elif spec.id == "gemini":
            names = [m["name"].removeprefix("models/") for m in data["models"]
                     if "generateContent" in m.get("supportedGenerationMethods", [])]
        else:
            names = [m["id"] for m in data["data"]]
        return [n for n in names if isinstance(n, str) and n][:MODELS_MAX]
    except (KeyError, TypeError, AttributeError):
        raise ClientError("bad_response") from None


def ask(
    spec: Spec, key: str, base_url: str, model: str, messages: list[dict], system: str = "",
    effort: str = "",
) -> tuple[str, dict]:
    """(answer, {"in": tokens, "out": tokens}) for a conversation.

    *messages* are {"role": "user"|"assistant", "content": text}, the person first.
    """
    if spec.id == "codex_cli":                 # a program on this machine, not HTTP
        try:
            return codex_cli.ask(messages, system, model, effort=effort)
        except codex_cli.CodexError as exc:
            raise ClientError(exc.code) from None
    if spec.id == "agy_cli":                   # also a program on this machine
        try:
            return agy_cli.ask(messages, system, model)
        except agy_cli.AgyError as exc:
            raise ClientError(exc.code) from None
    base = base_url.rstrip("/")
    headers = _headers(spec, key)
    limit = _MAX_TOKENS.get(spec.id, 1024)
    if effort:
        limit = max(limit, _EFFORT_TOKENS)
    if spec.id == "anthropic":
        url = f"{base}/messages"
        body: dict = {"model": model, "max_tokens": limit, "messages": list(messages)}
        if system:
            body["system"] = system
        if effort:
            body["output_config"] = {"effort": effort}
        if model in _ANTHROPIC_FALLBACK_MODELS:
            body["fallbacks"] = "default"
            headers["anthropic-beta"] = _ANTHROPIC_FALLBACK_BETA
    elif spec.id == "gemini":
        if not model.replace("-", "").replace(".", "").replace("_", "").isalnum():
            raise ClientError("bad_model")          # it becomes part of the address
        url = f"{base}/models/{model}:generateContent"
        body = {"contents": [{"role": "model" if m["role"] == "assistant" else "user",
                              "parts": [{"text": m["content"]}]} for m in messages],
                "generationConfig": {"maxOutputTokens": limit}}
        if effort:
            body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": effort}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
    else:
        url = f"{base}/v1/chat/completions" if spec.id == "ollama" else f"{base}/chat/completions"
        first = [{"role": "system", "content": system}] if system else []
        body = {"model": model, "messages": first + list(messages)}
        body["max_completion_tokens" if spec.id == "openai" else "max_tokens"] = limit
        if effort:
            body["reasoning_effort"] = effort

    try:
        data = _call("post", spec, url, headers, json=body, timeout=ASK_TIMEOUT_SEC)
    except ClientError as exc:
        if effort and exc.code == "request_refused":      # most often: a model without that level
            raise ClientError("bad_effort") from None
        raise
    try:
        if spec.id == "anthropic":
            if data.get("stop_reason") == "refusal":
                raise ClientError("refused")
            text = "".join(b.get("text", "") for b in data["content"] if b.get("type") == "text")
            used = data.get("usage") or {}
            tokens = (used.get("input_tokens"), used.get("output_tokens"))
        elif spec.id == "gemini":
            parts = data["candidates"][0].get("content", {}).get("parts", [])
            text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
            used = data.get("usageMetadata") or {}
            tokens = (used.get("promptTokenCount"), used.get("candidatesTokenCount"))
        else:
            text = data["choices"][0]["message"].get("content") or ""
            used = data.get("usage") or {}
            tokens = (used.get("prompt_tokens"), used.get("completion_tokens"))
        if not isinstance(text, str):
            raise ClientError("bad_response")
        usage = {k: v if isinstance(v, int) else 0 for k, v in zip(("in", "out"), tokens)}
    except (KeyError, TypeError, AttributeError, IndexError):
        raise ClientError("bad_response") from None
    if spec.kind == "local":
        text = _THINKING.sub("", text)
    text = text.strip()
    if not text:
        raise ClientError("no_text")
    return text[:TEXT_MAX], usage
