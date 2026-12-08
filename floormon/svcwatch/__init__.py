"""Certificate expiry, DNS answer and service-port checks (T-47).  Each check returns a small dict {state, ...}; `state` is ok / warn / bad / unknown.
Targets come only from a list a person wrote (`Targets`); a name that is not on the list is refused, so this cannot be used to scan.  The real network
calls are injected (`connect`, `resolve`) and have timeouts; the tests use fakes.  Not built: the collector wiring into the probe loop and the alert
rules that read these results."""
from __future__ import annotations

import re
import socket
import ssl
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

HOST = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
TIMEOUT_S = 4.0
WARN_DAYS, BAD_DAYS = 30, 7


class TargetError(ValueError):
    pass


@dataclass(frozen=True)
class Targets:
    """Hosts and ports a person listed.  Nothing else is ever contacted."""
    hosts: frozenset[str]
    ports: frozenset[int] = frozenset({443})

    def check(self, host: object, port: object = 443) -> tuple[str, int]:
        if not isinstance(host, str) or not HOST.fullmatch(host) or isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
            raise TargetError("target_bad")
        if host.lower() not in self.hosts or port not in self.ports:
            raise TargetError("target_not_listed")
        return host.lower(), port


def cert_state(days_left: float) -> str:
    return "bad" if days_left < BAD_DAYS else "warn" if days_left < WARN_DAYS else "ok"


def real_cert_not_after(host: str, port: int) -> datetime:
    """Reads the certificate the server presents, with the normal checks ON (a bad chain is reported by the exception, not hidden)."""
    ctx = ssl.create_default_context()
    with socket.create_connection((host, port), timeout=TIMEOUT_S) as raw, ctx.wrap_socket(raw, server_hostname=host) as tls:
        cert = tls.getpeercert()
    return datetime.fromtimestamp(ssl.cert_time_to_seconds(cert["notAfter"]), tz=timezone.utc)


def check_cert(targets: Targets, host: object, port: object = 443, *, not_after: Callable[[str, int], datetime] = real_cert_not_after,
               now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> dict[str, Any]:
    h, p = targets.check(host, port)
    try:
        end = not_after(h, p)
    except ssl.SSLCertVerificationError:
        return {"kind": "cert", "host": h, "port": p, "state": "bad", "why": "not_trusted_or_wrong_name"}      # an expired certificate also lands here
    except (OSError, ValueError, KeyError):
        return {"kind": "cert", "host": h, "port": p, "state": "unknown", "why": "unreachable"}
    days = (end - now()).total_seconds() / 86400
    return {"kind": "cert", "host": h, "port": p, "state": cert_state(days), "days_left": round(days, 1)}


def real_resolve(name: str) -> list[str]:
    return sorted({info[4][0] for info in socket.getaddrinfo(name, None, proto=socket.IPPROTO_TCP)})


def check_dns(targets: Targets, host: object, expected: object, *, resolve: Callable[[str], list[str]] = real_resolve) -> dict[str, Any]:
    h, _ = targets.check(host, 443)
    if not isinstance(expected, (list, tuple, set, frozenset)) or not expected or not all(isinstance(e, str) for e in expected):
        raise TargetError("expected_bad")
    try:
        got = set(resolve(h))
    except OSError:
        return {"kind": "dns", "host": h, "state": "bad", "why": "no_answer"}
    if got == set(expected):
        return {"kind": "dns", "host": h, "state": "ok"}
    return {"kind": "dns", "host": h, "state": "bad", "why": "answer_differs", "got": sorted(got)[:8]}


def real_connect(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=TIMEOUT_S):
            return True
    except OSError:
        return False


def check_port(targets: Targets, host: object, port: object, *, connect: Callable[[str, int], bool] = real_connect) -> dict[str, Any]:
    h, p = targets.check(host, port)
    return {"kind": "port", "host": h, "port": p, "state": "ok" if connect(h, p) else "bad"}
