"""AF 5.15 item 4: the zone feature may be switched on only where the server sees the real address of a client.
The result of the test is written to a file; the feature reads that file and stays off without a pass.

Two parts: the local test (a listener and a connection on this computer: the address the server sees must be the
address the client used) is run by this module; the LAN test (a second computer connects and its own address is
what the server sees) cannot be run from here, so it is recorded by a person with the observed address."""
from __future__ import annotations

import json
import socket
from datetime import datetime, timezone
from pathlib import Path

from .model import parse_ip


def local_test() -> dict:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        server.settimeout(3)
        client = socket.create_connection(server.getsockname(), timeout=3)
        peer, _ = server.accept()
        seen = peer.getpeername()[0]
        used = client.getsockname()[0]
        peer.close()
        client.close()
        return {"name": "local", "ok": seen == used, "client_used": used, "server_saw": seen}
    except OSError as err:
        return {"name": "local", "ok": False, "error": type(err).__name__}
    finally:
        server.close()


def lan_result(client_address: str, server_saw: str) -> dict:
    """A person connected from another computer (address client_address) and read what the server saw."""
    a, b = parse_ip(client_address), parse_ip(server_saw)
    return {"name": "lan", "ok": a is not None and a == b and not a.is_loopback, "client_used": client_address, "server_saw": server_saw}


def record(path: str | Path, results: list[dict], now: datetime | None = None) -> dict:
    ok = bool(results) and all(r.get("ok") for r in results) and {r.get("name") for r in results} >= {"local", "lan"}
    doc = {"at": (now or datetime.now(timezone.utc)).isoformat(), "passed": ok, "results": results,
           "note": "" if ok else "the zone feature stays off until the local test and the LAN test both pass"}
    Path(path).write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return doc


def zones_enabled(path: str | Path) -> bool:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8")).get("passed") is True
    except (OSError, ValueError, AttributeError):
        return False
