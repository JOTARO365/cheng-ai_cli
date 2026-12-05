"""Learning mode and the re-check (AF 5.32).  Nothing is written by itself: the learner proposes a map entry, and a person (an IT
administrator) decides.  The re-check finds ports whose room no longer agrees with where a machine of known place is seen."""
from __future__ import annotations

from .location_map import LocationMap, MapError, parse_map

ADMIN = "it_admin"


class Learner:
    def __init__(self, location_map: LocationMap) -> None:
        self._map = location_map
        self._baseline: set[tuple[str, str]] = set()

    def start(self, ports: list[tuple[str, str]]) -> None:
        """Take the table as it is now.  Whatever appears after this is what IT just plugged in."""
        self._baseline = set(ports)

    def appeared(self, ports: list[tuple[str, str]], known_macs: set[str]) -> list[dict]:
        """Machines that were not in the table when learning started and now are, on an access port."""
        new = sorted(set(ports) - self._baseline)
        return [{"mac": mac, "port": port, "known_machine": mac in known_macs, "in_map": port in self._map.ports, "is_uplink": port in self._map.uplinks}
                for mac, port in new if port not in self._map.uplinks]

    def propose(self, port: str, room: str) -> dict:
        data = self._map.as_dict()
        if port in self._map.uplinks:
            raise MapError("port_is_uplink")
        data["ports"][port] = room
        return parse_map(data).as_dict()                     # validated before anybody sees it as a proposal

    def apply(self, port: str, room: str, *, role: str) -> LocationMap:
        if role != ADMIN:
            raise PermissionError("only_it_admin")
        self._map = parse_map(self.propose(port, room))
        return self._map


def recheck(location_map: LocationMap, ports: list[tuple[str, str]], expected: dict[str, tuple[str, str]]) -> list[dict]:
    """expected: mac -> (device_id, room it is known to be in).  A port that the map puts in another room than a machine that sits
    there for certain means the map is wrong or a cable was swapped.  Uplinks and unmapped ports are skipped."""
    out = []
    for mac, port in ports:
        if mac not in expected or port in location_map.uplinks or port not in location_map.ports:
            continue
        device_id, room = expected[mac]
        if location_map.ports[port] != room:
            out.append({"code": "map_suspect", "device_id": device_id, "port": port, "map_says": location_map.ports[port], "expected": room})
    return out
