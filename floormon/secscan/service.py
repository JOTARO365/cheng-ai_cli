"""One scan at a time: facts, what will be sent, the AI's review, and the last result."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from floormon.ai import service as ai_service
from floormon.ai.catalogue import SPECS
from floormon.hardening import switches
from floormon.secscan import code as code_scan
from floormon.secscan import collect, review

log = logging.getLogger(__name__)


class ScanError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def _here(url: str) -> bool:
    """Whether an address is this computer and not another one on the network."""
    host = (urlsplit(url).hostname or "").lower()
    return host in ("localhost", "::1") or re.fullmatch(r"127(\.\d{1,3}){3}", host) is not None


class SecScan:
    """*sources* are the callables collect.collect reads; *path* keeps the last result."""

    def __init__(self, sources: Mapping[str, Callable[[], Any]], path: Path | None = None,
                 ai: Any = ai_service, code: code_scan.CodeBook | None = None) -> None:
        self._sources = sources
        self._path = path
        self._ai = ai
        self.code = code or code_scan.CodeBook(None, forbidden=[])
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
                found.append({"id": spec.id, "model": model, "external": self._leaves(spec)})
        return sorted(found, key=lambda m: m["external"])

    def _leaves(self, spec: Any) -> bool:
        """Whether what is sent leaves this computer: a "local" model may be on another machine."""
        return spec.external or not _here(getattr(self._ai, "base_url", lambda s: s.base_url)(spec))

    @staticmethod
    def _scopes(scopes: object) -> list[str]:
        if not isinstance(scopes, list) or not scopes or any(s not in collect.SCOPES for s in scopes):
            raise ScanError("bad_scope")
        return [s for s in collect.SCOPES if s in scopes]

    def _gather(self, scopes: object) -> dict:
        wanted = self._scopes(scopes)
        facts, missed = collect.collect(wanted, self._sources)
        sent = collect.outgoing(facts)
        found, files, counts = [], [], {}
        if "code" in wanted:
            try:
                folders, refused = self.code.usable()
                found, files, counts, partly = code_scan.look(folders)
            except Exception as exc:  # noqa: BLE001 - one broken part must not hide the rest
                log.warning("secscan: cannot read the code folders: %s", type(exc).__name__)
                refused, partly = True, True
            if refused or partly:
                missed.append("code")
        # what was shown is what is sent: the facts and every file
        seen = hashlib.sha256((sent + "\n" + code_scan.payload(files)).encode("utf-8", "replace")).hexdigest()
        return {"wanted": wanted, "facts": facts, "missed": missed, "sent": sent, "found": found,
                "files": files, "counts": counts, "hash": seen}

    def preview(self, scopes: object) -> dict:
        if not self._running.acquire(blocking=False):      # reading the folders twice at once helps nobody
            raise ScanError("busy", 429)
        try:
            got = self._gather(scopes)
        finally:
            self._running.release()
        return {"text": got["sent"], "hash": got["hash"], "facts": len(got["facts"]), "missed": got["missed"],
                **({"code": code_scan.shown(got["files"], got["counts"])} if "code" in got["wanted"] else {})}

    # ── scanning ────────────────────────────────────────────────────────────

    def run(self, role: str, scopes: object, provider: object, seen_hash: object,
            allow_code: object = None) -> dict:
        """Blocking.  With a provider, what is sent must be what was shown (*seen_hash*).  Code
        leaves this machine only for folders in *allow_code*, and only on the owner's word."""
        if not self._running.acquire(blocking=False):
            raise ScanError("busy", 429)
        try:
            got = self._gather(scopes)
            wanted, facts, missed, sent, now_hash = (got[k] for k in ("wanted", "facts", "missed", "sent", "hash"))
            model = None
            if provider:
                model = next((m for m in self.models(role) if m["id"] == provider), None)
                if model is None:
                    raise ScanError("model_not_allowed", 403)
                if seen_hash != now_hash:
                    raise ScanError("facts_changed", 409)
            ai = {"used": False, "reason": "" if provider else "no_model"}
            maybe, dropped = [], 0
            short: list[bool] = []

            def asking(data_class: str) -> Callable[[str, str], str]:
                def ask(system: str, text: str) -> str:
                    reply = self._ai.converse_with(role, model["id"], [{"role": "user", "content": text}], system, data_class)
                    read = (reply.get("usage") or {}).get("in")
                    # a local server cuts what does not fit its context and says nothing
                    if data_class == "company_code" and type(read) is int and read < len(text) // 8:
                        short.append(True)
                    return reply["text"]
                return ask

            if model and facts:
                ask = asking("security_facts")
                try:
                    maybe, dropped = review.review(facts, sent, ask)
                    ai = {"used": True, "reason": "", **model}
                except self._ai.AIError as exc:
                    ai = {"used": False, "reason": exc.code}
                except ValueError:
                    ai = {"used": False, "reason": "bad_reply"}
            files = got["files"]
            if model and model["external"]:
                allowed = {n for n in allow_code if type(n) is int} if isinstance(allow_code, list) and role == "owner" else set()
                files = [f for f in files if f["folder"] in allowed]
            code_ai = {"used": False, "reason": "", "files": 0, "total": sum(got["counts"].values()), "cut": 0}
            if got["files"] and model:
                if not files:
                    code_ai["reason"] = "code_not_allowed"
                else:
                    # counted before asking: it has left even if the answer is no good
                    code_ai.update(files=len(files), cut=sum(bool(f.get("cut")) for f in files))
                    try:
                        points, refuted = review.review_code(files, code_scan.payload(files), asking("company_code"))
                        maybe, dropped = maybe + points, dropped + refuted
                        code_ai.update(used=True, reason="context_small" if short else "")
                        if not ai["used"]:
                            ai = {"used": True, "reason": ai["reason"], **model}
                    except self._ai.AIError as exc:
                        code_ai["reason"] = exc.code
                    except ValueError:
                        code_ai["reason"] = "bad_reply"
            if got["counts"]:
                self.code.scanned(got["counts"])
            result = {
                "at": datetime.now(timezone.utc).isoformat(), "scopes": wanted,
                "sure": [{**{k: f[k] for k in ("code", "severity", "where", "detail", "scope")},
                          "private": f["code"] in collect.ACCOUNT_CODES}
                         for f in facts if f["severity"]]
                        + [{**f, "private": True} for f in code_scan.facts_of(got["found"])],
                "maybe": maybe, "dropped": dropped, "ai": ai, "code_ai": code_ai, "missed": missed,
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
