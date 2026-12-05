"""Network zones (T-12, AF 5.15): which zone a connection comes from, decided by the address of the real
TCP peer and never by a header the client wrote itself; and the two detectors that follow from it."""
from .model import Zone, ZoneError, ZoneMap, load_zones, parse_zones
from .resolve import ClientZone, client_address, client_zone
from .session import SessionZone

__all__ = ["Zone", "ZoneError", "ZoneMap", "load_zones", "parse_zones", "ClientZone", "client_address", "client_zone", "SessionZone"]
