"""Where a device is, at level 1 (T-92, AF 5.32): announced moves, devices that came back without notice, and the QR at the
wall socket.  Nothing here changes a network; it keeps a record, asks people, and says "room unknown" when nobody knows."""
from .book import LocationBook, LocationError, Location, SOURCES
from .limits import RateLimit

__all__ = ["LocationBook", "LocationError", "Location", "SOURCES", "RateLimit"]
