"""RealProbe — ping-based probe wrapping collectors/ping.py.

Design decisions (AF §5.2, A-67):
- RealProbe is constructed with a *pre-resolved* host (IP or hostname).
  Resolution of device_id → IP happens at the collector runner (T-07/T-89),
  not here.  This keeps the probe stateless and testable without a DB.
- We use ping_host(host, timeout_ms) ONLY — not check_node() — because
  check_node() writes to the SQLite Database directly, violating the new
  PostgreSQL store design (§5.26, D17).
- check() catches all exceptions from the subprocess so it never raises
  (contract requirement from base.Probe).
- Injectable clock for consistent ts in tests (same pattern as SimProbe).
- Optional ARP check (floormon/probes/arp.py): many phones and computers ignore
  ping, so a failed ping alone does not mean a LAN device is gone.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Callable, Optional

from collectors.ping import ping_host
from floormon.probes.base import ProbeResult

log = logging.getLogger(__name__)


class RealProbe:
    """Ping-based probe.  Satisfies the Probe Protocol (structural typing).

    Args:
        host:        IP address or hostname that was resolved from device_id
                     by the collector runner before constructing this probe.
        timeout_ms:  Ping timeout in milliseconds (default 1000).
        clock:       callable returning current UTC datetime (inject in tests).
        arp:         optional callable(host) -> True / False / None, asked only
                     when ping fails; True counts the device as present.
    """

    def __init__(
        self,
        host: str,
        timeout_ms: int = 1000,
        clock: Optional[Callable[[], datetime]] = None,
        arp: Optional[Callable[[str], Optional[bool]]] = None,
    ) -> None:
        if not host:
            raise ValueError("host must not be empty")
        self._host = host
        self._timeout_ms = timeout_ms
        self._arp = arp
        self._clock: Callable[[], datetime] = clock or (
            lambda: datetime.now(timezone.utc)
        )

    # ------------------------------------------------------------------
    # Probe interface (AF §5.2)
    # ------------------------------------------------------------------

    def check(self, device_id: str) -> ProbeResult:
        """Ping pre-configured host and return a ProbeResult.  Never raises."""
        ts = self._clock()
        try:
            result = ping_host(self._host, self._timeout_ms)
        except Exception as exc:  # ping_host should never raise, but guard anyway
            log.warning(
                "real-probe: unexpected error pinging %s (device=%s): %s",
                self._host,
                device_id,
                exc,
            )
            return ProbeResult(ok=False, detail=f"probe-error: {exc}", ts=ts)

        if not result.alive and self._answers_arp(device_id):
            return ProbeResult(
                ok=True, detail=f"no ping reply, answers ARP host={self._host}", ts=ts)

        latency = (
            int(round(result.latency_ms)) if result.latency_ms is not None else None
        )
        detail = (
            f"ping ok {latency}ms" if result.alive else f"ping failed host={self._host}"
        )
        return ProbeResult(
            ok=result.alive,
            detail=detail,
            ts=ts,
            latency_ms=latency,
        )

    def _answers_arp(self, device_id: str) -> bool:
        if self._arp is None:
            return False
        try:
            return self._arp(self._host) is True
        except Exception as exc:  # check() never raises
            log.warning("real-probe: ARP check of %s (device=%s) failed: %s",
                        self._host, device_id, exc)
            return False
