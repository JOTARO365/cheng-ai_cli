"""floormon/server/ai_config.py — AI provider configuration store.

Stores the active provider choice and API keys.
API keys are written to a secrets directory OUTSIDE the repo:
  %LOCALAPPDATA%\\vissanic\\secrets\\<provider>.key   (Windows)
  ~/.config/vissanic/secrets/<provider>.key         (Linux/WSL fallback)

The secrets directory is locked with icacls on Windows (owner only):
  icacls <dir> /inheritance:r /grant:r <user>:(OI)(CI)F /grant:r SYSTEM:(OI)(CI)F
  icacls <dir> /grant:r Administrators:(OI)(CI)F

Keys are NEVER written to the DB, logs, or HTTP responses.
Only the last 4 characters (key_hint) are shown in list responses.

The active provider is stored in a small JSON config file in the same
secrets directory: active_provider.json {"provider_id": "..."}
"""
from __future__ import annotations

import json
import logging
import os
import platform
import subprocess
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Provider catalogue (static metadata)
# ---------------------------------------------------------------------------

PROVIDERS: list[dict[str, Any]] = [
    {
        "id": "claude_cli",
        "label": "Claude (CLI lane)",
        "kind": "external",
        "description": "Claude via WSL fm-claude lane (requires CLI login)",
        "data_residency_warning": False,
        # icon: Simple Icons 13.21.0 (CC0), file at floormon/viewer/img/providers/
        "icon": "claude.svg",
    },
    {
        "id": "anthropic",
        "label": "Anthropic API",
        "kind": "external",
        "description": "Direct Anthropic API (requires API key)",
        "data_residency_warning": False,
        "icon": "anthropic.svg",
    },
    {
        "id": "openai",
        "label": "OpenAI API",
        "kind": "external",
        "description": "OpenAI-compatible API (requires API key)",
        "data_residency_warning": False,
        "icon": "openai.svg",
    },
    {
        "id": "gemini",
        "label": "Gemini",
        "kind": "external",
        "description": "Google AI (Gemini) API (requires API key)",
        "data_residency_warning": False,
        "icon": "googlegemini.svg",
    },
    {
        "id": "deepseek",
        "label": "DeepSeek",
        "kind": "external",
        "description": "DeepSeek API (OpenAI-compatible, requires API key)",
        # WHY: DeepSeek servers are operated in China; data may be subject to PRC law.
        # The UI should show a PDPA / data-residency warning before the user enables this.
        "data_residency_warning": True,
        # WHY null: DeepSeek has no Simple Icons entry; the UI falls back to initials "DS".
        "icon": None,
    },
    {
        "id": "ollama",
        "label": "Ollama (local)",
        "kind": "local",
        "description": "Local Ollama model (no key required)",
        "data_residency_warning": False,
        "icon": "ollama.svg",
    },
    {
        "id": "openai_local",
        "label": "LLM server (OpenAI-compatible)",
        "kind": "local",
        "description": "LM Studio, llama.cpp, vLLM or similar over HTTP on this machine or the LAN",
        "data_residency_warning": False,
        "icon": None,
    },
    {
        "id": "codex_cli",
        "label": "ChatGPT (Codex CLI)",
        "kind": "external",
        "description": "ChatGPT through the Codex CLI signed in on this machine; owner only, trial",
        "trial_only": True,
        "data_residency_warning": False,
        "icon": "openai.svg",
    },
    {
        "id": "agy_cli",
        "label": "Antigravity (agy CLI)",
        "kind": "external",
        "description": "Models through the Antigravity CLI signed in on this machine; owner only, trial",
        "trial_only": True,
        "data_residency_warning": False,
        "icon": None,
    },
    {
        "id": "chatgpt_siwc",
        "label": "ChatGPT (Sign in with ChatGPT)",
        "kind": "external",
        "description": (
            "ChatGPT via official Sign in with ChatGPT (SIWC) OAuth — "
            "uses your ChatGPT Plus/Pro plan; no API key required"
        ),
        "trial_only": True,
        "data_residency_warning": False,
        # Reuses the openai.svg icon (Simple Icons 13.21.0, CC0)
        "icon": "openai.svg",
    },
]

PROVIDER_IDS = {p["id"] for p in PROVIDERS}

# Providers that must not be used by confidential departments
EXTERNAL_PROVIDER_IDS = {p["id"] for p in PROVIDERS if p["kind"] == "external"}


# ---------------------------------------------------------------------------
# Secrets directory
# ---------------------------------------------------------------------------

def _secrets_dir() -> Path:
    """Return the platform-specific secrets directory path (not created yet)."""
    env_override = os.getenv("FM_SECRETS_DIR")
    if env_override:
        return Path(env_override)
    if platform.system() == "Windows":
        local_app = os.getenv("LOCALAPPDATA", os.path.expanduser("~"))
        return Path(local_app) / "vissanic" / "secrets"
    # Linux / WSL fallback
    return Path.home() / ".config" / "vissanic" / "secrets"


def _ensure_secrets_dir(d: Path) -> None:
    """Create the secrets directory and lock it on Windows."""
    d.mkdir(parents=True, exist_ok=True)

    if platform.system() == "Windows":
        try:
            # Lock down: remove inheritance, grant owner+SYSTEM+Administrators only
            user = os.getenv("USERNAME", "")
            subprocess.run(
                ["icacls", str(d), "/inheritance:r"],
                check=False, capture_output=True,
            )
            if user:
                subprocess.run(
                    ["icacls", str(d), "/grant:r", f"{user}:(OI)(CI)F"],
                    check=False, capture_output=True,
                )
            subprocess.run(
                ["icacls", str(d), "/grant:r", "SYSTEM:(OI)(CI)F"],
                check=False, capture_output=True,
            )
            subprocess.run(
                ["icacls", str(d), "/grant:r", "Administrators:(OI)(CI)F"],
                check=False, capture_output=True,
            )
        except Exception as exc:
            log.warning("ai_config: could not lock secrets dir: %s", exc)
    else:
        # Linux: 700
        try:
            d.chmod(0o700)
        except Exception:
            pass


def _key_path(provider_id: str) -> Path:
    return _secrets_dir() / f"{provider_id}.key"


def _active_path() -> Path:
    return _secrets_dir() / "active_provider.json"


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def get_active_provider_id() -> str | None:
    """Return the currently active provider ID, or None if not set."""
    p = _active_path()
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text())
        return d.get("provider_id")
    except Exception:
        return None


def set_active_provider_id(provider_id: str) -> None:
    """Persist the active provider ID to the secrets directory."""
    _ensure_secrets_dir(_secrets_dir())
    _active_path().write_text(json.dumps({"provider_id": provider_id}))


def get_api_key(provider_id: str) -> str | None:
    """Read the API key for provider_id from the secrets file, or None."""
    p = _key_path(provider_id)
    if not p.exists():
        return None
    try:
        return p.read_text().strip()
    except Exception:
        return None


def set_api_key(provider_id: str, key: str) -> None:
    """Write the API key for provider_id to the secrets file.

    The key is NEVER logged or included in any response.
    """
    d = _secrets_dir()
    _ensure_secrets_dir(d)
    kp = _key_path(provider_id)
    kp.write_text(key)
    # Lock the key file (Linux)
    if platform.system() != "Windows":
        try:
            kp.chmod(0o600)
        except Exception:
            pass
    log.info("ai_config: API key stored for provider=%s", provider_id)


def delete_api_key(provider_id: str) -> None:
    """Forget the stored key of a provider (no error if there is none)."""
    _key_path(provider_id).unlink(missing_ok=True)


def clear_active_provider() -> None:
    """No provider is active any more."""
    _active_path().unlink(missing_ok=True)


def key_hint(provider_id: str) -> str | None:
    """Return the last 4 characters of the stored key, or None if not set."""
    key = get_api_key(provider_id)
    if key and len(key) >= 4:
        return f"...{key[-4:]}"
    if key:
        return "...****"
    return None


def is_configured(provider_id: str) -> bool:
    """Return True if the provider has the config it needs to function."""
    if provider_id == "claude_cli":
        # Configured = lane wrapper installed (no key needed in this module)
        return True
    if provider_id == "ollama":
        # Configured = no key needed; always "configured" (may not be running)
        return True
    # anthropic, openai: need an API key
    return get_api_key(provider_id) is not None


def list_providers() -> list[dict[str, Any]]:
    """Return provider list with configured/active flags and key_hint.

    Keys are NEVER returned here — only key_hint (last 4 chars).
    """
    active = get_active_provider_id()
    result = []
    for p in PROVIDERS:
        pid = p["id"]
        result.append({
            "id": pid,
            "label": p["label"],
            "kind": p["kind"],
            "configured": is_configured(pid),
            "active": pid == active,
            "key_hint": key_hint(pid),
            "data_residency_warning": p.get("data_residency_warning", False),
            # icon: SVG filename in floormon/viewer/img/providers/, or null (use initials)
            "icon": p.get("icon"),
        })
    return result
