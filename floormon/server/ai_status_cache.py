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

        from floormon.ai import service
        spec = service.SPECS.get(provider_id)
        if spec is None:
            return "unavailable"
        if spec.kind == "subscription":
            return "connected" if service.configured(spec) else "not_configured"
        ok, code, _ = service.test(provider_id)
        if ok:
            return "connected"
        return "not_configured" if code == "no_key" else "unavailable"
    except Exception as exc:  # noqa: BLE001
        log.warning("ai_status_cache refresh[%s] error: %s", provider_id, type(exc).__name__)
        return "unavailable"
