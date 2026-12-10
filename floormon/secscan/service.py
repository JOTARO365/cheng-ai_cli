"""One scan at a time: facts, what will be sent, the AI's review, and the last result."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from floormon.ai import service as ai_service
from floormon.ai.catalogue import SPECS
from floormon.hardening import switches
from floormon.secscan import collect, review

log = logging.getLogger(__name__)


class ScanError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


class SecScan:
    """*sources* are the callables collect.collect reads; *path* keeps the last result."""

    def __init__(self, sources: Mapping[str, Callable[[], Any]], path: Path | None = None,
                 ai: Any = ai_service) -> None:
        self._sources = sources
        self._path = path
        self._ai = ai
        self._running = threading.Lock()
        self._last: dict | None = None

    # ── what may be asked ───────────────────────────────────────────────────

    def models(self, role: str) -> list[dict]:
        """Higher-tier models that can be asked by *role*; those on this machine first."""
        if not switches.ai_on():
            return []
        active = self._ai.ai_config.get_active_provider_id()
        found = []
        for spec in SPECS.values():
            # outside this machine only the provider an administrator switched on is used
            if not spec.can_ask or not self._ai.allowed(role, spec) or (spec.external and spec.id != active):
                continue
            if not self._ai.configured(spec):
                continue
            model = self._ai.model_of(spec)
            if review.is_strong(spec, model):
                found.append({"id": spec.id, "model": model, "external": spec.external})
        return sorted(found, key=lambda m: m["external"])

    @staticmethod
    def _scopes(scopes: object) -> list[str]:
        if not isinstance(scopes, list) or not scopes or any(s not in collect.SCOPES for s in scopes):
            raise ScanError("bad_scope")
        return [s for s in collect.SCOPES if s in scopes]

    def _gather(self, scopes: object) -> tuple[list[str], list[dict], list[str], str, str]:
        wanted = self._scopes(scopes)
        facts, missed = collect.collect(wanted, self._sources)
        sent = collect.outgoing(facts)
        return wanted, facts, missed, sent, hashlib.sha256(sent.encode("utf-8")).hexdigest()

    def preview(self, scopes: object) -> dict:
        _, facts, missed, sent, seen = self._gather(scopes)
        return {"text": sent, "hash": seen, "facts": len(facts), "missed": missed}

    # ── scanning ────────────────────────────────────────────────────────────

    def run(self, role: str, scopes: object, provider: object, seen_hash: object) -> dict:
        """Blocking.  With a provider, what is sent must be what was shown (*seen_hash*)."""
        if not self._running.acquire(blocking=False):
            raise ScanError("busy", 429)
        try:
            wanted, facts, missed, sent, now_hash = self._gather(scopes)
            model = None
            if provider:
                model = next((m for m in self.models(role) if m["id"] == provider), None)
                if model is None:
                    raise ScanError("model_not_allowed", 403)
                if seen_hash != now_hash:
                    raise ScanError("facts_changed", 409)
            ai = {"used": False, "reason": "" if provider else "no_model"}
            maybe, dropped = [], 0
            if model and facts:
                def ask(system: str, text: str) -> str:
                    return self._ai.converse_with(role, model["id"], [{"role": "user", "content": text}],
                                                  system, "security_facts")["text"]
                try:
                    maybe, dropped = review.review(facts, sent, ask)
                    ai = {"used": True, "reason": "", **model}
                except self._ai.AIError as exc:
                    ai = {"used": False, "reason": exc.code}
                except ValueError:
                    ai = {"used": False, "reason": "bad_reply"}
            result = {
                "at": datetime.now(timezone.utc).isoformat(), "scopes": wanted,
                "sure": [{**{k: f[k] for k in ("code", "severity", "where", "detail", "scope")},
                          "private": f["code"] in collect.ACCOUNT_CODES}
                         for f in facts if f["severity"]],
                "maybe": maybe, "dropped": dropped, "ai": ai, "missed": missed,
            }
            self._keep(result)
            return result
        finally:
            self._running.release()

    # ── the last result ─────────────────────────────────────────────────────

    def _keep(self, result: dict) -> None:
        self._last = result
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            staging = self._path.with_suffix(".tmp")
            staging.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
            os.replace(staging, self._path)
        except OSError as exc:
            log.warning("secscan: cannot keep the result: %s", type(exc).__name__)

    def last(self) -> dict | None:
        if self._last is None and self._path is not None:
            try:
                value = json.loads(self._path.read_text(encoding="utf-8"))
                self._last = value if isinstance(value, dict) else None
            except (OSError, ValueError):
                pass
        return self._last
