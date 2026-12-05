"""One audit run.  Order: the scope is read and checked first; every address looked at is inside it; the rate is
limited; the result is compared with what is registered and with the run before."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Callable

from . import fingerprint
from .findings import finding, firmware_check, worst
from .scope import PORTS, AuditScope, ScopeError
from .sources import Network, Observation, norm_mac

CAMERA_PORT = 554


class AuditError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Audit:
    def __init__(self, scope: AuditScope, network: Network, *, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 sleep: Callable[[float], None] = time.sleep, firmware_policy: dict | None = None, extra_oui: dict | None = None,
                 zone_of: Callable[[str], str] = lambda ip: "") -> None:
        self._scope, self._net, self._now, self._sleep = scope, network, clock, sleep
        self._policy, self._oui, self._zone_of = firmware_policy or {}, extra_oui or {}, zone_of

    # ── looking ─────────────────────────────────────────────────────────────

    def _observe(self) -> list[Observation]:
        known = {ip: mac for ip, mac in self._net.arp().items() if self._scope.contains(ip)}      # outside the scope: dropped unread
        seen = 0
        out: list[Observation] = []
        for ip in self._scope.hosts():
            if ip not in known:                      # only what answered in the table is looked at further: no sweep of the empty
                continue
            if seen and seen % self._scope.per_second == 0:
                self._sleep(1.0)
            seen += 1
            ports, banner = self._net.open_ports(ip, PORTS)
            out.append(Observation(ip, known[ip], ports, banner, self._net.onvif(ip), self._net.firmware(ip), "arp"))
        return out

    # ── comparing ───────────────────────────────────────────────────────────

    def run(self, registered: list[dict], previous: dict | None = None) -> dict:
        """registered: [{"device_id", "ip", "mac"?, "kind"?}].  previous: the report of the run before."""
        if self._scope is None:
            raise AuditError("no_scope")
        try:
            seen = self._observe()
        except ScopeError as err:
            raise AuditError(err.args[0]) from None
        now = self._now().isoformat()
        by_mac = {r["mac"].upper().replace(":", "-"): r for r in registered if r.get("mac")}
        by_ip = {r["ip"]: r for r in registered if r.get("ip")}
        assets, rows = [], []
        matched: set[str] = set()
        for ob in seen:
            fp = fingerprint.guess(ob.mac, ob.ports, ob.banner, ob.onvif, self._oui)
            reg = by_mac.get(ob.mac) or by_ip.get(ob.ip)
            device_id = reg["device_id"] if reg else ""
            if reg:
                matched.add(reg["device_id"])
                if reg.get("mac") and norm_mac(reg["mac"]) != ob.mac:
                    rows.append(finding("moved_device", ob.ip, device_id, expected_mac=norm_mac(reg["mac"]), seen_mac=ob.mac))
                elif reg.get("ip") and reg["ip"] != ob.ip:
                    rows.append(finding("moved_device", ob.ip, device_id, expected_ip=reg["ip"], seen_ip=ob.ip))
            else:
                rows.append(finding("unknown_device", ob.ip, "", mac=ob.mac, vendor=fp.vendor, kind=fp.kind, confidence=fp.confidence))
            if 23 in ob.ports:
                rows.append(finding("telnet_open", ob.ip, device_id))
            if fp.kind == "camera":
                rows += self._camera(ob, device_id)
            if fp.randomised:
                rows.append(finding("randomised_mac", ob.ip, device_id))
            fw = firmware_check(fp.vendor, "", ob.firmware, self._policy) if ob.firmware else None
            if fw:
                fw["device_id"] = device_id
                rows.append(fw)
            assets.append({"device_id": device_id, "ip": ob.ip, "mac": ob.mac, "vendor": fp.vendor, "kind": fp.kind, "confidence": fp.confidence,
                           "why": fp.why, "ports": ob.ports, "firmware": ob.firmware, "zone": self._zone_of(ob.ip), "last_seen": now})
        for reg in registered:
            if reg.get("ip") and self._scope.contains(reg["ip"]) and reg["device_id"] not in matched:
                rows.append(finding("missing_device", reg["ip"], reg["device_id"]))
        diff = self._diff(assets, previous, rows)
        return {"at": now, "scope": {"networks": [str(n) for n in self._scope.networks], "approved_by": self._scope.approved_by,
                                     "approved_on": self._scope.approved_on.isoformat()},
                "hosts_seen": len(seen), "assets": assets, "findings": rows, "worst": worst(rows), "diff": diff,
                "limits": ["only hosts that answered in the ARP table were looked at", "a kind is a guess", "no password was tried",
                           "nothing is said to be safe"]}

    def _camera(self, ob: Observation, device_id: str) -> list[dict]:
        if CAMERA_PORT not in ob.ports:
            return [finding("camera_login_unknown", ob.ip, device_id, why="no RTSP port answered")]
        code = self._net.rtsp(ob.ip, CAMERA_PORT)              # a request with no account; the answer's status is all that is read
        if code == 200:
            return [finding("camera_stream_open", ob.ip, device_id, status=code)]
        if code in (401, 403):
            return []
        return [finding("camera_login_unknown", ob.ip, device_id, status=code)]

    def _diff(self, assets: list[dict], previous: dict | None, rows: list[dict]) -> dict:
        before = {a["mac"]: a for a in (previous or {}).get("assets", []) if a.get("mac")}
        now = {a["mac"]: a for a in assets if a.get("mac")}
        new = sorted(m for m in now if m not in before) if previous else []
        gone = sorted(m for m in before if m not in now)
        changed = []
        for mac, a in now.items():
            old = before.get(mac)
            if old and (sorted(old.get("ports", [])) != sorted(a["ports"]) or old.get("firmware") != a["firmware"] or old.get("ip") != a["ip"]):
                changed.append(mac)
                if sorted(old.get("ports", [])) != sorted(a["ports"]):
                    rows.append(finding("ports_changed", a["ip"], a["device_id"], before=old.get("ports", []), now=a["ports"]))
        for mac in new:
            rows.append(finding("new_on_network", now[mac]["ip"], now[mac]["device_id"], mac=mac))
        return {"new": new, "gone": gone, "changed": sorted(changed)}
