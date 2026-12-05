"""The two detectors of AF 5.15.  They read events and flows that are handed to them (the log of this system, an
optional firewall or RADIUS log) and return findings; they open no incident themselves, and the probe only ever
connects to targets the owner listed.

A finding: {kind, subject, summary, evidence, severity, ts}.  Text that came from a log is cut and cleaned."""
from __future__ import annotations

import re
from typing import Any, Callable, Iterable

from .model import ZoneMap, parse_ip

KIND_ACCOUNT, KIND_BREACH, KIND_EXTERNAL = "external_access", "zone_breach", "external_access"
FINDINGS_MAX = 200
_TEXT = re.compile(r"[^\w .@:/\-฀-๿]")


def _clean(value: object, limit: int = 60) -> str:
    return _TEXT.sub("", str(value))[:limit]


def internal_account_from_untrusted(events: Iterable[dict], zones: ZoneMap, internal: Iterable[str]) -> list[dict]:
    """A sign-in or session of an internal account that came from an untrusted address.  One finding for each
    account and address, however often it happened; a failed attempt is not a sign-in and is not reported here."""
    names = {str(n).lower() for n in internal}
    found: dict[tuple[str, str], dict] = {}
    for event in events:
        if not isinstance(event, dict) or event.get("outcome") != "success":
            continue
        account = _clean(event.get("account")).lower()
        zone = zones.zone_of(event.get("address"))
        if account not in names or zone.trusted:
            continue
        address = _clean(event.get("address"))
        key = (account, address)
        row = found.setdefault(key, {"kind": KIND_ACCOUNT, "subject": account, "severity": "high", "ts": event.get("ts"), "count": 0,
                                     "summary": f"Internal account {account} signed in from {address} in the untrusted zone {zone.id}",
                                     "evidence": {"account": account, "address": address, "zone": zone.id}})
        row["count"] += 1
        row["ts"] = event.get("ts") or row["ts"]
    return list(found.values())[:FINDINGS_MAX]


def zone_breach(flows: Iterable[dict], allowed: Iterable[dict], zones: ZoneMap) -> list[dict]:
    """Traffic from an untrusted address to a trusted one that went through and that no rule allows.
    allowed: [{"to_zone": id, "ports": [..]}].  A blocked flow is the system working and is not a finding."""
    rules = [r for r in allowed if isinstance(r, dict)]
    found: dict[tuple[str, str, int], dict] = {}
    for flow in flows:
        if not isinstance(flow, dict) or str(flow.get("action", "")).lower() not in ("allow", "accept", "pass", "established"):
            continue
        source, target = zones.zone_of(flow.get("src")), zones.zone_of(flow.get("dst"))
        port = flow.get("port") if isinstance(flow.get("port"), int) and not isinstance(flow.get("port"), bool) else 0
        if source.trusted or not target.trusted:
            continue
        if any(r.get("to_zone") == target.id and port in (r.get("ports") or []) for r in rules):
            continue
        key = (_clean(flow.get("src")), _clean(flow.get("dst")), port)
        found.setdefault(key, {"kind": KIND_BREACH, "subject": f"{source.id}->{target.id}", "severity": "high", "ts": flow.get("ts"),
                               "summary": f"{key[0]} ({source.id}) reached {key[1]} ({target.id}) on port {port}",
                               "evidence": {"src": key[0], "dst": key[1], "port": port, "from_zone": source.id, "to_zone": target.id}})
    return list(found.values())[:FINDINGS_MAX]


def segmentation_probe(targets: Iterable[dict], allowlist: Iterable[dict], zones: ZoneMap, connect: Callable[[str, int], bool],
                       probe_zone: str) -> dict:
    """From a machine on an untrusted network, try to connect to inside targets.  The right answer is "cannot".
    Only (host, port) pairs the owner listed are tried, and only hosts that are really in a trusted zone: a target
    that is not on the list, or is not inside, is not tried and is counted as skipped.  Returns {findings, tried, skipped}."""
    listed = {(str(a.get("host")), int(a.get("port"))) for a in allowlist if isinstance(a, dict) and isinstance(a.get("port"), int)}
    source = zones.by_id(probe_zone)
    if source is None or source.trusted:
        return {"findings": [], "tried": 0, "skipped": len(list(targets)), "note": "the probe machine must be in an untrusted zone"}
    findings, tried, skipped = [], 0, 0
    for target in targets:
        host, port = (str(target.get("host")), target.get("port")) if isinstance(target, dict) else ("", None)
        if not isinstance(port, int) or (host, port) not in listed or parse_ip(host) is None or not zones.zone_of(host).trusted:
            skipped += 1
            continue
        tried += 1
        if connect(host, port):
            findings.append({"kind": KIND_BREACH, "subject": f"{probe_zone}->{zones.zone_of(host).id}", "severity": "high", "ts": None,
                             "summary": f"From {probe_zone} a connection to {host}:{port} succeeded; it should not",
                             "evidence": {"host": host, "port": port, "from_zone": probe_zone}})
    return {"findings": findings, "tried": tried, "skipped": skipped, "note": ""}


class SimNetwork:
    """A pretend network for the Sim mode: holes is the set of (host, port) that answer."""

    def __init__(self, holes: Iterable[tuple[str, int]] = ()) -> None:
        self.holes = set(holes)
        self.calls: list[tuple[str, int]] = []

    def connect(self, host: str, port: int) -> bool:
        self.calls.append((host, port))
        return (host, port) in self.holes
