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
import ipaddress
from datetime import datetime
from typing import Callable, Protocol

from floormon.devices.registry import IpPlan

FAILS_TO_LOST = 3
OKS_TO_RETURN = 2
STATES = ("normal", "moving", "lost", "found_unlocated", "relocated_stale_ip", "relocated_ok", "ip_conflict", "zone_breach", "resolved")


class RelocationError(ValueError):
    pass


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
    ot: bool = False                          # a control device (OT): reported, never given advice about changing its address
    last_seen_ip: str = ""
    last_seen_room: str = ""
    stale_told: bool = False                  # IT was already told that its address does not fit its room: not told again after a lost/return


@dataclass(frozen=True)
class Observation:
    ping_ok: bool
    ip: str = ""                              # the address it answered on
    mac_seen: bool | None = None              # None = no MAC table available (a flat network)
    owner_of_ip: str = ""                     # the MAC that answers on `ip`, when known ("" = not known)


@dataclass(frozen=True)
class Outcome:
    known: Known
    event: dict | None = None


def _mac(text: object) -> str:
    return str(text).strip().lower().replace("-", ":") if isinstance(text, str) else ""


def _check(known: Known, obs: Observation, now: datetime) -> None:
    if known.state not in STATES:
        raise RelocationError("state_unknown")
    if not isinstance(now, datetime) or now.tzinfo is None or (known.moving_until is not None and (not isinstance(known.moving_until, datetime) or known.moving_until.tzinfo is None)):
        raise RelocationError("time_needs_a_zone")
    if not isinstance(obs.ping_ok, bool) or obs.mac_seen not in (True, False, None) or not isinstance(obs.mac_seen, (bool, type(None))) or not isinstance(obs.ip, str) or not isinstance(obs.owner_of_ip, str):
        raise RelocationError("observation_bad")


def _event(kind: str, known: Known, **more: object) -> dict:
    return {"kind": kind, "device_id": known.device_id, **more}


def _room_of(where: LocationSource, device_id: str) -> str | None:
    """The room a source names, or None when it does not know, answers oddly or fails: not knowing is not an error."""
    try:
        place = where.current(device_id)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(place, dict) or place.get("source") == "unknown":
        return None
    room = place.get("location_id")
    return room.strip() if isinstance(room, str) and room.strip() else None


def _valid_ip(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
        return True
    except ValueError:
        return False


def step(known: Known, obs: Observation, now: datetime, *, plan: IpPlan | None, where: LocationSource, zone_trusted: Callable[[str], bool] = lambda room: True) -> Outcome:
    _check(known, obs, now)
    moving = known.state == "moving" and known.moving_until is not None and now < known.moving_until
    mine, theirs = _mac(known.mac), _mac(obs.owner_of_ip)
    if obs.ping_ok:
        fails, oks = 0, known.oks + 1
        base = replace(known, fails=0, oks=oks, last_seen_ip=obs.ip or known.last_seen_ip)
    else:
        fails, oks = (0 if moving else known.fails + 1), 0                   # the count starts when the declared move ends
        base = replace(known, fails=fails, oks=0)

    if obs.ping_ok and mine and theirs and theirs != mine:                   # another machine answers on this address
        if known.state != "ip_conflict":
            return Outcome(replace(base, state="ip_conflict"), _event("ip_conflict", known, ip=obs.ip, other_mac=obs.owner_of_ip))
        return Outcome(base)

    if not obs.ping_ok:
        if moving or known.state == "lost":
            return Outcome(base)                                              # a declared move hides the outage
        if fails >= FAILS_TO_LOST and obs.mac_seen is not True:
            why = "moving_expired" if known.state == "moving" else "no_answer"
            return Outcome(replace(base, state="lost", lost_since=now, moving_until=None), _event("lost", known, why=why, since=now.isoformat(), last_ip=known.last_seen_ip, last_room=known.last_seen_room, expected_room=known.expected_room))
        return Outcome(base)

    # it answers
    if known.state == "lost" and oks < OKS_TO_RETURN:
        return Outcome(base)                                                  # one good round is not a return
    cleared = False
    if known.state == "ip_conflict":
        if not (theirs and theirs == mine):
            return Outcome(base)                                              # still in conflict, or the owner of the address is not known
        known = replace(known, state="normal")                                # the other machine is gone: judge the device as usual, then say resolved
        base = replace(base, state="normal")
        cleared = True
    room = _room_of(where, known.device_id)
    if room is None:
        if known.state in ("lost", "moving"):
            return Outcome(replace(base, state="found_unlocated", lost_since=None, moving_until=None), _event("found_unlocated", known, ip=obs.ip))
        if cleared:
            return Outcome(replace(base, state="ip_conflict"))                # the room is not known, so the address cannot be judged: not resolved yet
        return Outcome(base)
    base = replace(base, last_seen_room=room)
    try:
        trusted = bool(zone_trusted(room))
    except Exception:  # noqa: BLE001
        trusted = False                                                       # cannot tell the zone: do not call it safe
    ip_ok = _valid_ip(obs.ip)
    fits = ip_ok and _fits_room(plan, obs.ip, room)
    if known.expected_room and room != known.expected_room:                   # somewhere else than where it was remembered
        if not trusted:
            return Outcome(replace(base, state="zone_breach", lost_since=None, moving_until=None, expected_room=room), _event("zone_breach", known, room=room, was=known.expected_room))
        state = "relocated_ok" if fits else "relocated_stale_ip"
        return Outcome(replace(base, state=state, lost_since=None, moving_until=None, expected_room=room, expected_ip=obs.ip if fits else known.expected_ip, stale_told=not fits),
                       _event("relocated", known, was=known.expected_room, room=room, old_ip=known.expected_ip, ip=obs.ip, ok=fits, range_known=_has_range(plan, room), ot=known.ot, ip_unknown=not ip_ok,
                              should_be=[] if (fits or known.ot) else _ranges_of(plan, room)))
    # in the remembered room (or no room was remembered yet)
    base = replace(base, expected_room=known.expected_room or room)
    if fits:
        base = replace(base, stale_told=False)                                # an address that fits again may be reported again if it later drifts
    if not trusted and known.state in ("lost", "moving", "found_unlocated"):
        return Outcome(replace(base, state="zone_breach", lost_since=None, moving_until=None), _event("zone_breach", known, room=room, was=room))   # back, but in a room that is not trusted
    if known.state == "zone_breach":
        if not trusted:
            return Outcome(base)
        back = "relocated_ok" if fits else "relocated_stale_ip"               # the zone is trusted again: follow the state underneath
        return Outcome(replace(base, state=back, expected_ip=obs.ip if fits else known.expected_ip, stale_told=not fits), _event("zone_cleared", known, room=room, ip=obs.ip, ok=fits, ot=known.ot, should_be=[] if (fits or known.ot) else _ranges_of(plan, room)))
    if known.state == "relocated_stale_ip":
        if fits:
            return Outcome(replace(base, state="resolved", expected_ip=obs.ip, stale_told=False), _event("resolved", known, ip=obs.ip, via="stale_ip"))
        return Outcome(base)
    if ip_ok and not fits:                                                    # the address does not belong to this room (any state but a stale one already told)
        told = known.stale_told
        return Outcome(replace(base, state="relocated_stale_ip", lost_since=None, moving_until=None, stale_told=True),
                       None if told else _event("ip_mismatch", known, room=room, ip=obs.ip, should_be=[] if known.ot else _ranges_of(plan, room), ot=known.ot))
    if known.state in ("lost", "moving", "found_unlocated"):
        return Outcome(replace(base, state="normal", lost_since=None, moving_until=None, expected_ip=obs.ip if ip_ok else known.expected_ip, stale_told=False), _event("returned", known, ip=obs.ip))
    if cleared:
        return Outcome(replace(base, state="resolved"), _event("resolved", known, ip=obs.ip, via="conflict"))
    if known.state in ("resolved", "relocated_ok"):
        return Outcome(replace(base, state="normal", expected_ip=obs.ip if ip_ok else known.expected_ip))      # quiet: this move was already told once
    return Outcome(base)


def _ranges_of(plan: IpPlan | None, room: str) -> list[str]:
    return [str(r.net) for r in plan.ranges if r.room == room] if plan else []


def _has_range(plan: IpPlan | None, room: str) -> bool:
    """Does the plan say which addresses belong to this room?  When it does not, "the address fits" only means nothing contradicts it."""
    return bool(plan and any(r.room == room for r in plan.ranges))


def _fits_room(plan: IpPlan | None, ip: str, room: str) -> bool:
    """No ranges for this room (no agreement) = any address fits.  Otherwise the address must lie in one of them."""
    mine = [r for r in plan.ranges if r.room == room] if plan else []
    if not mine:
        return True
    found = plan.range_of(ip) if plan else None
    return bool(found and found.room == room)
