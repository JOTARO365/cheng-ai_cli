"""audit_scope.yaml: the networks that may be looked at, who allowed it and when.  No file, or a file that is
incomplete, means no run.  Only private networks are accepted: this tool looks at the company's own network."""
from __future__ import annotations

import ipaddress
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Iterator

HOSTS_MAX = 1024
RATE_MAX = 50
PORTS = (22, 23, 80, 443, 554, 8000, 8080, 9100)          # the short list of AF 5.19 (8000-8080 as the two usual ones)


class ScopeError(ValueError):
    pass


@dataclass(frozen=True)
class AuditScope:
    networks: tuple[Any, ...]
    approved_by: str
    approved_on: date
    max_hosts: int = 256
    per_second: int = 10

    def contains(self, address: object) -> bool:
        try:
            ip = ipaddress.ip_address(str(address))
        except ValueError:
            return False
        return any(ip.version == n.version and ip in n for n in self.networks)

    def hosts(self) -> Iterator[str]:
        count = 0
        for net in self.networks:
            for host in net.hosts() if net.num_addresses > 2 else net:
                count += 1
                if count > self.max_hosts:
                    raise ScopeError("scope_too_large")
                yield str(host)

    def require(self, targets: list[str]) -> None:
        if any(not self.contains(t) for t in targets):
            raise ScopeError("target_outside_scope")


def _private(net: Any) -> bool:
    return net.is_private and not net.is_unspecified and not net.is_multicast


def parse_scope(data: object, today: date | None = None) -> AuditScope:
    if not isinstance(data, dict):
        raise ScopeError("scope_not_an_object")
    cidrs = data.get("allowed")
    if not isinstance(cidrs, list) or not cidrs or len(cidrs) > 32:
        raise ScopeError("allowed_missing")
    nets = []
    for text in cidrs:
        try:
            net = ipaddress.ip_network(str(text).strip(), strict=False)
        except ValueError:
            raise ScopeError("cidr_bad") from None
        if not _private(net):
            raise ScopeError("not_a_private_network")
        nets.append(net)
    who = data.get("approved_by")
    if not isinstance(who, str) or not who.strip() or len(who) > 80:
        raise ScopeError("approved_by_missing")
    raw_day = data.get("approved_on")
    try:
        day = raw_day if isinstance(raw_day, date) else date.fromisoformat(str(raw_day))
    except ValueError:
        raise ScopeError("approved_on_missing") from None
    if day > (today or date.today()):
        raise ScopeError("approved_on_in_the_future")
    limit = data.get("max_hosts", 256)
    rate = data.get("per_second", 10)
    if not (isinstance(limit, int) and not isinstance(limit, bool) and 1 <= limit <= HOSTS_MAX):
        raise ScopeError("max_hosts_bad")
    if not (isinstance(rate, int) and not isinstance(rate, bool) and 1 <= rate <= RATE_MAX):
        raise ScopeError("per_second_bad")
    scope = AuditScope(tuple(nets), who.strip(), day, limit, rate)
    sum(1 for _ in scope.hosts())                          # a scope bigger than its own limit is refused now
    return scope


def load_scope(path: str | Path, today: date | None = None) -> AuditScope:
    p = Path(path)
    if not p.is_file():
        raise ScopeError("no_scope")
    text = p.read_text(encoding="utf-8")
    if p.suffix.lower() == ".json":
        data = json.loads(text)
    else:
        import yaml
        data = yaml.safe_load(text)
    return parse_scope(data, today)
