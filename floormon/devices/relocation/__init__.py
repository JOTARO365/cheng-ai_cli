"""Moved-equipment detector (T-90): the transition rules of docs/ARCHITECTURE_FLOORMON.md §5.32, as one pure function.

`step()` gets what is remembered about a device and one round of observations and returns the new state plus at most one event.  It reads the place
through a `LocationSource` (a stub in tests) and the address ranges from `IpPlan` (T-89).  It never touches the network: the probes that fill in `Observation`
(ping, ARP/DHCP, switch tables) are not built here.  States this module owns: normal, lost, relocated_stale_ip, relocated_ok, ip_conflict, zone_breach,
resolved; `moving` and `found_unlocated` are set by T-92 and only read (or, for found_unlocated, suggested) here.

Rules in short: a device is "lost" only after FAILS_TO_LOST failed rounds in a row AND its MAC is not seen (or the MAC table is not available); it comes
back only after OKS_TO_RETURN good rounds (no flicker).  While `moving` has not expired, nothing is lost.  When the moving period ends without the device
coming back, it is lost.  A device that returns somewhere else is relocated_ok if its address lies in the range of the new room (or the company has no such
ranges), relocated_stale_ip if it does not; a different MAC on its address is ip_conflict; an untrusted zone turns a relocation into zone_breach."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Callable, Protocol

from floormon.devices.registry import IpPlan

FAILS_TO_LOST = 3
OKS_TO_RETURN = 2
STATES = ("normal", "moving", "lost", "found_unlocated", "relocated_stale_ip", "relocated_ok", "ip_conflict", "zone_breach", "resolved")


class LocationSource(Protocol):
    def current(self, device_id: str) -> dict:
        """{"location_id": str | None, "source": "device|declared|user_reported|unknown", "confidence": float}"""


@dataclass(frozen=True)
class Known:
    device_id: str
    mac: str = ""
    expected_ip: str = ""
    expected_room: str = ""
    state: str = "normal"
    moving_until: datetime | None = None
    lost_since: datetime | None = None
    fails: int = 0
    oks: int = 0
    ot: bool = False


@dataclass(frozen=True)
class Observation:
    ping_ok: bool
    ip: str = ""                              # the address it answered on
    mac_seen: bool | None = None              # None = no MAC table available (a flat network)
    owner_of_ip: str = ""                     # the MAC that answers on `ip`, when known


@dataclass(frozen=True)
class Outcome:
    known: Known
    event: dict | None = None


def _event(kind: str, known: Known, **more: object) -> dict:
    return {"kind": kind, "device_id": known.device_id, **more}


def step(known: Known, obs: Observation, now: datetime, *, plan: IpPlan | None, where: LocationSource, zone_trusted: Callable[[str], bool] = lambda room: True) -> Outcome:
    moving = known.state == "moving" and known.moving_until is not None and now < known.moving_until
    if obs.ping_ok:
        fails, oks = 0, known.oks + 1
    else:
        fails, oks = known.fails + 1, 0
    base = replace(known, fails=fails, oks=oks)

    # another machine on this device's address
    if obs.ping_ok and obs.owner_of_ip and known.mac and obs.owner_of_ip.lower() != known.mac.lower():
        if known.state != "ip_conflict":
            return Outcome(replace(base, state="ip_conflict"), _event("ip_conflict", known, ip=obs.ip, other_mac=obs.owner_of_ip))
        return Outcome(base)

    if not obs.ping_ok:
        if moving:
            return Outcome(base)                                              # a declared move hides the outage
        if known.state == "moving":                                          # the moving period ended and it did not come back
            return Outcome(replace(base, state="lost", lost_since=now), _event("lost", known, why="moving_expired"))
        if known.state == "lost":
            return Outcome(base)
        if fails >= FAILS_TO_LOST and obs.mac_seen is not True and known.state not in ("lost", "ip_conflict"):
            return Outcome(replace(base, state="lost", lost_since=now), _event("lost", known, since=now.isoformat()))
        return Outcome(base)

    # it answers
    if known.state in ("lost",) and oks < OKS_TO_RETURN:
        return Outcome(base)                                                  # one good round is not a return
    if known.state in ("relocated_stale_ip", "ip_conflict") and known.expected_room and not _in_wrong_range(known, obs, plan, where):
        return Outcome(replace(base, state="resolved"), _event("resolved", known, ip=obs.ip))
    place = where.current(known.device_id) or {}
    room = place.get("location_id") if place.get("source") != "unknown" else None
    if room is None:
        if known.state in ("lost", "moving"):
            return Outcome(replace(base, state="found_unlocated", lost_since=None, moving_until=None), _event("found_unlocated", known, ip=obs.ip))
        return Outcome(base if known.state != "lost" else replace(base, state="normal", lost_since=None))
    if not known.expected_room or room == known.expected_room:
        if known.state in ("lost", "moving", "found_unlocated", "resolved"):
            return Outcome(replace(base, state="normal", lost_since=None, moving_until=None), _event("returned", known, ip=obs.ip))
        return Outcome(base)
    # it is somewhere else
    if not zone_trusted(room):
        if known.state != "zone_breach":
            return Outcome(replace(base, state="zone_breach", lost_since=None, moving_until=None), _event("zone_breach", known, room=room, was=known.expected_room))
        return Outcome(base)
    fits = _fits_room(plan, obs.ip, room)
    new_state = "relocated_ok" if fits else "relocated_stale_ip"
    if known.state == new_state:
        return Outcome(base)
    return Outcome(replace(base, state=new_state, lost_since=None, moving_until=None),
                   _event("relocated", known, was=known.expected_room, room=room, old_ip=known.expected_ip, ip=obs.ip, ok=fits,
                          should_be=_ranges_of(plan, room) if not fits else []))


def _ranges_of(plan: IpPlan | None, room: str) -> list[str]:
    return [str(r.net) for r in plan.ranges if r.room == room] if plan else []


def _fits_room(plan: IpPlan | None, ip: str, room: str) -> bool:
    """No ranges for this room (no agreement) = any address fits.  Otherwise the address must lie in one of them."""
    mine = [r for r in plan.ranges if r.room == room] if plan else []
    if not mine:
        return True
    found = plan.range_of(ip) if plan else None
    return bool(found and found.room == room)


def _in_wrong_range(known: Known, obs: Observation, plan: IpPlan | None, where: LocationSource) -> bool:
    place = where.current(known.device_id) or {}
    room = place.get("location_id")
    if known.state == "ip_conflict":
        return bool(obs.owner_of_ip and known.mac and obs.owner_of_ip.lower() != known.mac.lower())
    return bool(room and not _fits_room(plan, obs.ip, room))
