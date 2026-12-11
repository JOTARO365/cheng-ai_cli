"""Saved AI settings and who may use them.

Keys and the active provider are the files ai_config already keeps (outside the
repository); model and address per provider are in ai_settings.json beside them.
A key is sent only to the address it was saved for: changing a local server's
address forgets its key.
"""
from __future__ import annotations

from floormon.ratelimit import Breaker, Limited

import json
import logging
import os
import time
from typing import Any
from urllib.parse import urlsplit

from floormon.ai import agy_cli, client, codex_cli
from floormon.ai.catalogue import SPECS, Spec
from floormon.hardening import switches
from floormon.server import ai_config

log = logging.getLogger(__name__)

# "admin" is the development stub's role.
ADMINS = frozenset({"admin", "owner", "it_admin"})
OWNERS = frozenset({"admin", "owner"})

KEY_MAX = 512
MODEL_MAX = 200
PROMPT_MAX = 2000
DEFAULT_PROMPT = "ตอบสั้น ๆ หนึ่งประโยคว่าคุณพร้อมใช้งาน"

# Environment variables that already worked as a key before there was a settings page.
_ENV_KEYS = {"anthropic": "ANTHROPIC_API_KEY", "gemini": "GEMINI_API_KEY",
             "openai": "OPENAI_API_KEY", "deepseek": "DEEPSEEK_API_KEY"}


class AIError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def spec_of(provider_id: object) -> Spec:
    if not isinstance(provider_id, str) or provider_id not in SPECS:
        raise AIError("unknown_provider")
    return SPECS[provider_id]


def allowed(role: str, spec: Spec) -> bool:
    return role in (OWNERS if spec.kind == "subscription" else ADMINS)


def check(role: str, spec: Spec) -> None:
    if not allowed(role, spec):
        raise AIError("owner_only" if spec.kind == "subscription" else "forbidden", 403)


# ── saved settings ──────────────────────────────────────────────────────────

def _settings_path():
    return ai_config._secrets_dir() / "ai_settings.json"


def _load() -> dict:
    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def saved(provider_id: str) -> dict:
    entry = _load().get(provider_id)
    return entry if isinstance(entry, dict) else {}


def _store(provider_id: str, entry: dict) -> None:
    data = _load()
    data[provider_id] = entry
    path = _settings_path()
    ai_config._ensure_secrets_dir(path.parent)
    staging = path.with_name(path.name + ".new")
    staging.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(staging, path)


def base_url(spec: Spec) -> str:
    if spec.kind != "local":
        return spec.base_url                       # a saved value can never redirect a key
    if spec.id == "ollama" and not saved(spec.id).get("base_url"):
        env = os.getenv("OLLAMA_HOST", "")
        if env and safe_local_url(env):
            return env
    value = saved(spec.id).get("base_url") or spec.base_url
    return value if safe_local_url(value) else spec.base_url


def model_of(spec: Spec) -> str:
    return saved(spec.id).get("model") or spec.default_model


def effort_of(spec: Spec) -> str:
    """The saved effort; "" leaves it to the provider."""
    value = saved(spec.id).get("effort")
    return value if value in spec.efforts else ""


def key_of(spec: Spec) -> str:
    if spec.key == "none":
        return ""
    return ai_config.get_api_key(spec.id) or os.getenv(_ENV_KEYS.get(spec.id, ""), "")


def safe_local_url(url: object) -> bool:
    """http(s) to this machine or a private LAN address, written as an IP or localhost."""
    if not isinstance(url, str) or len(url) > 300 or any(c.isspace() for c in url):
        return False
    try:
        parts = urlsplit(url)
        parts.port                                  # raises on a bad port
    except ValueError:
        return False
    if (parts.scheme not in ("http", "https") or parts.query or parts.fragment
            or parts.username is not None or parts.password is not None or "\\" in url):
        return False
    from floormon.server.api_v1 import _is_safe_base_url
    return _is_safe_base_url(url)


# ── actions ─────────────────────────────────────────────────────────────────

def configured(spec: Spec) -> bool:
    if spec.kind == "api":
        return bool(key_of(spec))
    if spec.kind == "local":
        return bool(model_of(spec))
    if spec.id == "codex_cli":
        return codex_cli.looks_ready()
    if spec.id == "agy_cli":
        return agy_cli.looks_ready()
    if spec.id == "chatgpt_siwc":
        from floormon.server.siwc import load_credentials
        return bool(load_credentials().get("access_token"))
    return False


def describe(role: str) -> list[dict]:
    """The provider list for the settings page.  No keys, only their last 4 characters."""
    rows = ai_config.list_providers()
    for row in rows:
        spec = SPECS.get(row["id"])
        if spec is None:
            continue
        row.update(
            kind=spec.kind, external=spec.external, key=spec.key, can_ask=spec.can_ask,
            allowed=allowed(role, spec), model=model_of(spec),
            base_url=base_url(spec) if spec.kind == "local" else "",
            effort=effort_of(spec), efforts=list(spec.efforts),
            configured=configured(spec))
    return rows


def save(role: str, provider_id: object, *, api_key: object = "", url: object = "",
         model: object = "", effort: object = "", activate: bool = True) -> dict:
    """Store what was given; empty fields keep their saved value."""
    spec = spec_of(provider_id)
    check(role, spec)
    if not all(isinstance(v, str) for v in (api_key, url, model, effort)):
        raise AIError("bad_request")
    api_key, url, model, effort = api_key.strip(), url.strip(), model.strip(), effort.strip()
    if effort and effort != "default" and effort not in spec.efforts:
        raise AIError("bad_effort")
    if api_key and (spec.key == "none" or len(api_key) > KEY_MAX
                    or not (api_key.isascii() and api_key.isprintable() and " " not in api_key)):
        raise AIError("bad_key")
    if model and (len(model) > MODEL_MAX or not model.isprintable()):
        raise AIError("bad_model")
    entry = dict(saved(spec.id))
    forget = False
    if url:
        if spec.kind != "local" or not safe_local_url(url):
            raise AIError("bad_url")
        url = url.rstrip("/")
        forget = spec.key != "none" and url != base_url(spec)
        entry["base_url"] = url
    if model:
        entry["model"] = model
    if effort == "default":                      # back to the provider's own choice
        entry.pop("effort", None)
    elif effort:
        entry["effort"] = effort
    if forget and not api_key:
        ai_config.delete_api_key(spec.id)        # never send the old key to a new address
    if url or model or effort:
        _store(spec.id, entry)
    if api_key:
        ai_config.set_api_key(spec.id, api_key)
    if activate:
        ai_config.set_active_provider_id(spec.id)
    _forget_status(spec.id)
    return {"set": spec.id, "has_key": bool(api_key), "key_removed": bool(forget and not api_key),
            "model": model, "activated": bool(activate)}


def remove_key(role: str, provider_id: object) -> None:
    spec = spec_of(provider_id)
    check(role, spec)
    if spec.id == "chatgpt_siwc":
        from floormon.server.siwc import delete_credentials
        delete_credentials()
    else:
        ai_config.delete_api_key(spec.id)
    if ai_config.get_active_provider_id() == spec.id:
        ai_config.clear_active_provider()
    _forget_status(spec.id)


def _forget_status(provider_id: str) -> None:
    from floormon.server import ai_status_cache
    ai_status_cache.invalidate(provider_id)


def test(provider_id: str) -> tuple[bool, str, dict]:
    """(ok, error code, {"models": [...]}) for an api or local provider."""
    spec = SPECS[provider_id]
    key = key_of(spec)
    if spec.key == "required" and not key:
        return False, "no_key", {}
    try:
        models = client.list_models(spec, key, base_url(spec))
    except client.ClientError as exc:
        return False, exc.code, {}
    return True, "", {"models": models}


BREAKER = Breaker()


def ask(role: str, prompt: object = "", provider_id: object = None) -> dict:
    """Ask the given (or the active) provider one question.  Blocking."""
    chosen = provider_id or ai_config.get_active_provider_id()
    if not chosen:
        raise AIError("no_provider", 409)
    spec = spec_of(chosen)
    check(role, spec)
    if not spec.can_ask:
        raise AIError("ask_unsupported", 409)
    if not isinstance(prompt, str):
        raise AIError("bad_request")
    prompt = prompt.strip() or DEFAULT_PROMPT
    if len(prompt) > PROMPT_MAX:
        raise AIError("prompt_too_long")
    try:
        prompt.encode("utf-8")
    except UnicodeEncodeError:
        raise AIError("bad_request") from None
    return _send(spec, [{"role": "user", "content": prompt}], "", "test_prompt")


def _ready(spec: Spec) -> tuple[str, str]:
    """(key, model) of a provider that can be asked; AIError otherwise."""
    if not spec.can_ask:
        raise AIError("ask_unsupported", 409)
    key, model = key_of(spec), model_of(spec)
    if spec.key == "required" and not key:
        raise AIError("no_key", 409)
    if not model:
        raise AIError("no_model", 409)
    return key, model


def _send(spec: Spec, messages: list[dict], system: str, data_class: str) -> dict:
    if not switches.ai_on():                      # kill switch FM_AI=off (floormon.hardening.switches)
        raise AIError("ai_off", 503)
    key, model = _ready(spec)
    started = time.monotonic()
    try:
        BREAKER.allow(spec.id)
    except Limited as exc:
        raise AIError("provider_busy", 503) from exc               # callers fall back to what needs no model
    try:
        effort = effort_of(spec)
        text, usage = client.ask(spec, key, base_url(spec), model, messages, system,
                                 **({"effort": effort} if effort else {}))
    except client.ClientError as exc:
        BREAKER.done(spec.id, False)
        raise AIError(exc.code, 502) from None
    BREAKER.done(spec.id, True)
    if spec.external:
        log.info("AUDIT external_llm_call provider=%s model=%s data_class=%s",
                 spec.id, model, data_class)
    return {"provider": spec.id, "model": model, "text": text, "usage": usage,
            "external": spec.external, "latency_ms": int((time.monotonic() - started) * 1000)}


def _active() -> Spec:
    chosen = ai_config.get_active_provider_id()
    if not chosen or chosen not in SPECS:
        raise AIError("no_provider", 409)
    return SPECS[chosen]


def _check_asker(role: str, spec: Spec) -> None:
    """A personal subscription answers its owner only, whoever activated it."""
    if spec.kind == "subscription":
        check(role, spec)


def active_state(role: str) -> dict:
    """Which provider the system uses and whether it can answer *role* ("reason" if not)."""
    try:
        spec = _active()
        _check_asker(role, spec)
        _, model = _ready(spec)
    except AIError as exc:
        return {"available": False, "reason": exc.code}
    return {"available": True, "reason": "", "provider": spec.id, "model": model,
            "external": spec.external}


def converse_with(role: str, provider_id: str, messages: list[dict], system: str,
                  data_class: str) -> dict:
    """Like converse, for a named provider: the active one, or one on this machine."""
    spec = spec_of(provider_id)
    check(role, spec)
    if spec.external and spec.id != ai_config.get_active_provider_id():
        raise AIError("not_active", 409)
    return _send(spec, messages, system, data_class)


def converse(role: str, messages: list[dict], system: str, data_class: str) -> dict:
    """Send a conversation to the active provider, for any feature.  Blocking.

    The caller checks who may use the feature; only providers an administrator
    activated and that can be asked ever answer, subscriptions to the owner only.
    """
    spec = _active()
    _check_asker(role, spec)
    return _send(spec, messages, system, data_class)
