"""Switching the staff door on and off while the system runs.

The door is off until an administrator turns it on (or the start command asks
for it).  The choice is kept beside the certificate keys: whether it is on, the
address and port, and which parts staff may use.  A change that cannot be
carried out leaves things as they were.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
from pathlib import Path
from typing import Any, Callable

from floormon.lan import certs, net
from floormon.lan import server as lan_server
from floormon.remote import catalogue

log = logging.getLogger(__name__)

PARTS = ("report", "mine", "answers")      # report a problem, see own reports, see IT's answer
DEFAULT_PORT = 8443
PORT_MIN, PORT_MAX = 1024, 65535
START_WAIT_SEC = 5.0


class LanError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def local_addresses() -> list[str]:
    """This computer's private IPv4 addresses, the one used for the network first."""
    found: list[str] = []
    try:
        found.append(net.primary_address())
    except ValueError:
        pass
    try:
        rows = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        rows = []
    for row in rows:
        address = row[4][0]
        if address not in found and net.is_lan_or_local(address) and not address.startswith("127."):
            found.append(address)
    return found


def _default() -> dict:
    return {"enabled": False, "address": "", "port": DEFAULT_PORT,
            "parts": {name: True for name in PARTS}}


class Controller:
    def __init__(self, *, folder: Path, publish: Path, kit: Path,
                 make_app: Callable[[str, Callable[[], dict]], Any],
                 from_command: dict | None = None,
                 addresses: Callable[[], list[str]] | None = None,
                 serve: Callable = lan_server.serve) -> None:
        self._folder = folder                  # certificate keys and the settings
        self._publish = publish                # the authority's certificate, to hand out
        self._kit = kit                        # what IT copies to a staff computer
        self._make_app = make_app
        self._command = from_command
        self._addresses = addresses or local_addresses
        self._serve = serve
        self._lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._running: tuple[str, int] | None = None
        self._error = ""
        self._fingerprint = ""
        self._settings = self._load()

    # ── what is kept ────────────────────────────────────────────────────────

    def _load(self) -> dict:
        settings = _default()
        try:
            kept = json.loads((self._folder / "settings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return settings
        if not isinstance(kept, dict):
            return settings
        settings["enabled"] = kept.get("enabled") is True
        if isinstance(kept.get("address"), str):
            settings["address"] = kept["address"]
        if type(kept.get("port")) is int and PORT_MIN <= kept["port"] <= PORT_MAX:
            settings["port"] = kept["port"]
        parts = kept.get("parts")
        if isinstance(parts, dict):
            settings["parts"] = {name: parts.get(name) is not False for name in PARTS}
        return settings

    def _save(self) -> None:
        self._folder.mkdir(parents=True, exist_ok=True)
        staging = self._folder / "settings.json.new"
        staging.write_text(json.dumps(self._settings, indent=2), encoding="utf-8")
        os.replace(staging, self._folder / "settings.json")

    # ── what others ask ─────────────────────────────────────────────────────

    @property
    def url(self) -> str:
        """Where staff go, or "" while the door is shut."""
        if self._running is None or self._task is None or self._task.done():
            return ""
        return f"https://{self._running[0]}:{self._running[1]}"

    def parts(self) -> dict:
        return dict(self._settings["parts"])

    def certificate(self) -> Path | None:
        return self._publish if self._publish.is_file() else None

    def state(self) -> dict:
        addresses = self._addresses()
        running = bool(self.url)
        address = self._running[0] if running else self._settings["address"]
        error = self._error
        if running and address not in addresses and not address.startswith("127."):
            error = "address_gone"             # the computer's address changed meanwhile
        return {"running": running, "enabled": self._settings["enabled"] or running,
                "address": address or (addresses[0] if addresses else ""),
                "port": self._running[1] if running else self._settings["port"],
                "addresses": addresses, "parts": self.parts(), "url": self.url,
                "error": error, "from_command": self._command is not None,
                "fingerprint": self._fingerprint if self.certificate() else "",
                "agent_kit": str(self._kit) if self._kit.is_dir() else ""}

    # ── changing it ─────────────────────────────────────────────────────────

    def needs_opening(self, enabled: bool, address: str, port: int) -> bool:
        """Whether a change would open a door that is not open like that now."""
        return enabled and (not self.url or self._running != (address, port))

    async def start_saved(self) -> None:
        """At start-up: what the start command asks for, else what was left on."""
        async with self._lock:
            wanted = None
            if self._command:
                wanted = (self._command["address"], self._command["port"])
            elif self._settings["enabled"]:
                wanted = (self._settings["address"], self._settings["port"])
            if wanted is None:
                return
            try:
                if not self._command and wanted[0] not in self._addresses():
                    raise LanError("address_gone", 409)
                await self._open(*wanted)
            except LanError as exc:
                self._error = exc.code
                log.error("lan: the staff door cannot open: %s", exc.code)

    async def apply(self, enabled: object, address: object, port: object, parts: object) -> dict:
        if not isinstance(enabled, bool):
            raise LanError("bad_request")
        if (not isinstance(parts, dict) or set(parts) - set(PARTS)
                or any(not isinstance(v, bool) for v in parts.values())):
            raise LanError("bad_request")
        if type(port) is not int or not PORT_MIN <= port <= PORT_MAX:
            raise LanError("bad_port")
        if not isinstance(address, str):
            raise LanError("bad_address")
        async with self._lock:
            before = self._running if self.url else None
            if enabled:
                if address not in self._addresses() and (address, port) != before:
                    raise LanError("bad_address")
                if before != (address, port):
                    await self._close()
                    try:
                        await self._open(address, port)
                    except LanError:
                        if before:             # keep what worked
                            try:
                                await self._open(*before)
                            except LanError as exc:
                                self._error = exc.code
                        raise
            else:
                await self._close()
            self._error = ""
            self._settings.update(enabled=enabled, address=address, port=port,
                                  parts={**self._settings["parts"], **parts})
            try:
                await asyncio.to_thread(self._save)
            except OSError:
                raise LanError("cannot_save", 500) from None
            return self.state()

    async def _open(self, address: str, port: int) -> None:
        try:
            net.check_bind(address)
        except ValueError:
            raise LanError("bad_address") from None
        try:
            files = await asyncio.to_thread(certs.ensure, address, self._folder, self._publish)
        except (OSError, ValueError) as exc:
            log.error("lan: certificates: %s", type(exc).__name__)
            raise LanError("certificate_failed", 500) from None
        try:
            lan_server.open_socket(address, port).close()
        except OSError:
            raise LanError("port_busy", 409) from None
        url = f"https://{address}:{port}"
        door = self._make_app(url, self.parts)
        task = asyncio.create_task(self._serve(
            door, address, port, str(files["certificate"]), str(files["key"])), name="lan-door")
        if not await self._listening(task, address, port):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise LanError("port_busy", 409)
        self._task, self._running, self._error = task, (address, port), ""
        self._fingerprint = files["fingerprint"]
        try:
            await asyncio.to_thread(catalogue.build_kit, self._kit, files["authority"])
        except OSError as exc:                 # staff can still report problems
            log.warning("lan: the agent folder was not made: %s", type(exc).__name__)

    async def _listening(self, task: asyncio.Task, address: str, port: int) -> bool:
        loop = asyncio.get_running_loop()
        until = loop.time() + START_WAIT_SEC
        while loop.time() < until and not task.done():
            try:
                _, writer = await asyncio.wait_for(asyncio.open_connection(address, port), 1.0)
            except (OSError, asyncio.TimeoutError):
                await asyncio.sleep(0.05)
                continue
            writer.close()
            return True
        return False

    async def _close(self) -> None:
        task, self._task, self._running = self._task, None, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def close(self) -> None:
        """At shutdown.  What was chosen stays chosen."""
        async with self._lock:
            await self._close()
