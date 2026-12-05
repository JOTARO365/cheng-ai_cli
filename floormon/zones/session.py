"""The zone is bound to a session when it starts (the hello).  The address is looked at again on every use; a
move to a worse zone takes the special rights away at once and for the rest of that session."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from .model import UNKNOWN, Zone, ZoneMap
from .resolve import client_zone


@dataclass
class SessionZone:
    zones: ZoneMap
    proxies: tuple[str, ...] = ()
    audit: Callable[..., None] = lambda event, **fields: None
    zone: Zone = UNKNOWN
    address: str = ""
    privileged: bool = False
    demoted: bool = False
    _log: list[str] = field(default_factory=list)

    def hello(self, peer: object, headers: dict | None = None, wants_privilege: bool = False) -> Zone:
        found = client_zone(self.zones, peer, headers, self.proxies)
        self.zone, self.address = found.zone, found.address
        self.privileged = bool(wants_privilege and self.zone.trusted)      # only a trusted zone may hold the rights
        self.demoted = False
        return self.zone

    def seen(self, peer: object, headers: dict | None = None) -> Zone:
        """Call on every request or message.  Returns the zone now.  Rights are only ever given at the hello:
        a better zone later does not give them back."""
        found = client_zone(self.zones, peer, headers, self.proxies)
        if found.address == self.address:
            return self.zone
        if self.zones.worse(self.zone, found.zone):
            self.privileged, self.demoted = False, True
            self.audit("zone_worse", before=self.zone.id, after=found.zone.id)
        self.address, self.zone = found.address, found.zone
        return self.zone
