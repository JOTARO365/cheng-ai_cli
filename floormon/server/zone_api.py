"""Network zones over HTTP (docs/ZONES.md).

    GET /api/v1/zones     the zones, the zone of this request, whether the zone feature is allowed to be on,
                          the latest zone findings, and the access requests waiting for a person

Read only.  Signed-in IT users on this machine.  The zone of the request is decided from the TCP peer of this
connection and never from a header; deciding who may do what by zone happens in floormon.gate.  Approving an
access request is done on the approvals page, not here and never in chat."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok
from floormon.server.monitor_api import IT_ROLES
from floormon.zones import ZoneMap, client_zone, envcheck
from floormon.zones.findings import Findings

log = logging.getLogger(__name__)


def create_router(*, zones: ZoneMap, env_file: Any, findings: Findings, approvals: Any, verifier: Any, proxies: tuple[str, ...] = ()) -> APIRouter:
    router = APIRouter(prefix="/api/v1/zones")

    def _gate_cards() -> list[dict]:
        if approvals is None:
            return []
        try:
            return [{k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in c.items()}
                    for c in approvals.board(60) if str(c.get("action", "")).startswith("gate.")]
        except Exception as exc:  # noqa: BLE001
            log.warning("zones: the access requests could not be read: %s", type(exc).__name__)
            return []

    @router.get("")
    async def overview(request: Request) -> JSONResponse:
        if not _is_direct_local_browser(request):
            return _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return _err("forbidden", "IT sign-in required", 403)
        peer = request.client.host if request.client else ""
        mine = client_zone(zones, peer, dict(request.headers), proxies)
        enabled = envcheck.zones_enabled(env_file)
        cards = await asyncio.to_thread(_gate_cards)
        return _ok({
            "enabled": enabled,
            "enabled_note": "" if enabled else "env_not_passed",
            "me": {"zone": mine.zone.id, "trusted": mine.zone.trusted, "address": mine.address},
            "zones": [{"id": z.id, "trust": z.trust, "cidrs": [str(n) for n in z.cidrs], "vlan": z.vlan, "ssid": z.ssid} for z in zones.zones],
            "findings": findings.latest(50),
            "requests": cards,
            "pending": sum(1 for c in cards if c.get("status") == "open"),
        })

    return router
