"""floormon/server/ai_status_cache.py — 60-second cache for AI provider status.

WHY cache: health checks call WSL/external APIs; calling on every GET /ai/status
would be too slow for a dashboard that polls frequently.

The cache is an in-memory dict protected by a threading.Lock.
Cache TTL: FM_AI_STATUS_CACHE_TTL_S (default 60 seconds).
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any

log = logging.getLogger(__name__)

_CACHE_TTL = float(os.getenv("FM_AI_STATUS_CACHE_TTL_S", "60"))

_lock = threading.Lock()
# {provider_id: {"state": str, "ts": float}}
_cache: dict[str, dict[str, Any]] = {}


def get_cached_status(provider_id: str) -> dict[str, Any]:
    """Return cached status dict for provider_id, refreshing if stale."""
    now = time.monotonic()
    with _lock:
        entry = _cache.get(provider_id)
        if entry and (now - entry["ts"]) < _CACHE_TTL:
            return entry

    # Cache miss or stale — refresh
    state = _refresh_status(provider_id)
    with _lock:
        _cache[provider_id] = {"state": state, "ts": time.monotonic()}
    return {"state": state}


def invalidate(provider_id: str | None = None) -> None:
    """Invalidate cache for one provider, or all if provider_id is None."""
    with _lock:
        if provider_id is None:
            _cache.clear()
        else:
            _cache.pop(provider_id, None)


def _refresh_status(provider_id: str) -> str:
    """Call the provider's health check and return a state string."""
    try:
        if provider_id == "claude_cli":
            from ai.providers.claude_cli import ClaudeCliProvider
            p = ClaudeCliProvider()
            return p.health_detail().get("state", "unavailable")

        if provider_id == "anthropic":
            import os
            from ai.providers.anthropic import AnthropicProvider
            from floormon.server.ai_config import get_api_key
            key = get_api_key("anthropic") or os.getenv("ANTHROPIC_API_KEY", "")
            if not key:
                return "not_configured"
            p = AnthropicProvider(api_key=key)
            return "connected" if p.health() else "unavailable"

        if provider_id == "gemini":
            import os
            from ai.providers.gemini import GeminiProvider
            from floormon.server.ai_config import get_api_key
            key = get_api_key("gemini") or os.getenv("GEMINI_API_KEY", "")
            if not key:
                return "not_configured"
            p = GeminiProvider(api_key=key)
            return "connected" if p.health() else "unavailable"

        if provider_id in ("openai", "deepseek"):
            from floormon.server.ai_config import get_api_key
            key = get_api_key(provider_id)
            return "connected" if key else "not_configured"

        if provider_id == "ollama":
            import httpx
            import os
            base = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434")
            try:
                r = httpx.get(f"{base}/api/tags", timeout=5.0)
                return "connected" if r.status_code == 200 else "unavailable"
            except Exception:
                return "unavailable"

        return "unavailable"
    except Exception as exc:
        log.warning("ai_status_cache refresh[%s] error: %s", provider_id, exc)
        return "unavailable"
