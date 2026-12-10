"""Which addresses may be asked with ARP (T-90, A-76).

The list is floormon/devices/scan_allowlist.yaml.  No file: as before (the owner, 2026-12-10: "only a file limits it").  With a file, only addresses in it
are asked.  A file that cannot be understood allows nothing: a typing mistake must not open the whole network.

    targets:
      - 192.168.1.0/24
      - 192.168.5.20
"""
from __future__ import annotations

import ipaddress
import logging
from pathlib import Path

log = logging.getLogger(__name__)

PATH = Path(__file__).resolve().parents[1] / "devices" / "scan_allowlist.yaml"
TARGETS_MAX = 256
_SIZE_MAX = 16 * 1024
_cache: tuple[tuple, list | None] | None = None


def _read(path: Path) -> list:
    import yaml

    if path.stat().st_size > _SIZE_MAX:
        raise ValueError("too big")
    data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    targets = data.get("targets") if isinstance(data, dict) else None
    if not isinstance(targets, list) or len(targets) > TARGETS_MAX or not all(isinstance(t, str) for t in targets):
        raise ValueError("needs a list named targets")
    return [ipaddress.IPv4Network(t.strip()) for t in targets]          # host bits set (192.168.1.5/24) is refused


def targets(path: Path | None = None) -> list | None:
    """The allowed networks, or None when there is no file (nothing is limited)."""
    global _cache
    path = path or PATH
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    except OSError:
        return []
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if _cache is None or _cache[0] != key:
        try:
            found = _read(path)
        except Exception as exc:  # noqa: BLE001 - unreadable, not YAML, not addresses: ask nothing
            log.error("scan allowlist: cannot use %s (%s); nothing is asked", path.name, type(exc).__name__)
            found = []
        _cache = (key, found)
    return _cache[1]


def allowed(address: ipaddress.IPv4Address) -> bool:
    found = targets()
    return found is None or any(address in net for net in found)


def covers(network: ipaddress.IPv4Network) -> bool:
    """May every address of *network* be asked?  A search of a whole segment needs this: an address it skipped would look unused."""
    found = targets()
    return found is None or any(network.subnet_of(net) for net in ipaddress.collapse_addresses(found))
