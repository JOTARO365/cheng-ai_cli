"""Inventory and baselines over HTTP (docs/INVENTORY.md).

    GET  /api/v1/inventory                      one line per device (counts only), the baselines and the software policy
    GET  /api/v1/inventory/{device_id}          software, settings, drift, lifecycle, history of one device
    POST /api/v1/inventory/{device_id}/software {items:[{name,version}], source}     the full list installed now
    POST /api/v1/inventory/{device_id}/config   {values:{setting:value}, source}      the settings now
    POST /api/v1/inventory/{device_id}/lifecycle {purchased, stage, eol_override}
    POST /api/v1/inventory/baselines            {name, kinds, expected}      owner or administrator
    POST /api/v1/inventory/baselines/{name}/remove
    POST /api/v1/inventory/policy               {allowed, prohibited}        owner or administrator

Signed-in IT users on this machine; writes need an allowed Origin.  Nothing here reaches into a device: it
records what a person or a tool reported and compares it.  The audit log records which device or baseline.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.inventory.book import Inventory
from floormon.inventory.rules import InventoryError
from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.server.monitor_api import IT_ROLES
from floormon.work import rules as work_rules

log = logging.getLogger(__name__)


def create_router(*, inventory: Inventory, verifier: Any, allowed_origins: frozenset[str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/inventory")

    def _refuse(request: Request, *, write: bool, approve: bool = False):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return None, _err("forbidden", "IT sign-in required", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        if approve and session.get("role") not in work_rules.APPROVER_ROLES:
            return None, _err("forbidden", "the owner or an IT administrator only", 403)
        return session, None

    async def _do(call: Any, *args: Any, **kwargs: Any) -> tuple[Any, JSONResponse | None]:
        try:
            return await asyncio.to_thread(lambda: call(*args, **kwargs)), None
        except InventoryError as exc:
            return None, _err(exc.code, f"inventory: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("inventory: failed: %s", type(exc).__name__)
            return None, _err("store_error", "the inventory cannot be used", 500)

    @router.get("")
    async def fleet(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        if refused:
            return refused
        found, bad = await _do(inventory.fleet)
        if bad is not None:
            return bad
        return _ok({**found, "me": {"sub": session.get("user_id"), "role": session.get("role")}})

    @router.get("/{device_id}")
    async def one(device_id: str, request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        found, bad = await _do(inventory.device, device_id)
        return bad if bad is not None else _ok(found)

    def _report(route: str, method: str, field: str) -> None:
        @router.post("/{device_id}/" + route)
        async def handler(device_id: str, request: Request) -> JSONResponse:
            session, refused = _refuse(request, write=True)
            if refused:
                return refused
            body, bad = await _read_object(request)
            if bad:
                return bad
            kwargs: dict[str, Any] = {"by": str(session.get("user_id"))}
            if method != "set_lifecycle":
                kwargs["source"] = body.get("source", "manual")
            found, bad = await _do(getattr(inventory, method), device_id, body if method == "set_lifecycle" else body.get(field), **kwargs)
            if bad is not None:
                return bad
            await audit.record(request, session, f"inventory_{route}", device_id)
            return _ok(found)
        handler.__name__ = f"inventory_{route}"

    _report("software", "report_software", "items")
    _report("config", "report_config", "values")
    _report("lifecycle", "set_lifecycle", "")

    @router.post("/baselines")
    async def baseline(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True, approve=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        found, bad = await _do(inventory.set_baseline, body.get("name"), body.get("kinds", []), body.get("expected"), by=str(session.get("user_id")))
        if bad is not None:
            return bad
        await audit.record(request, session, "inventory_baseline", str(body.get("name")), version=found["version"])
        return _ok(found)

    @router.post("/baselines/{name}/remove")
    async def remove_baseline(name: str, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True, approve=True)
        if refused:
            return refused
        _, bad = await _do(inventory.remove_baseline, name, by=str(session.get("user_id")))
        if bad is not None:
            return bad
        await audit.record(request, session, "inventory_baseline_removed", name)
        return _ok({"removed": name})

    @router.post("/policy")
    async def policy(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True, approve=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        found, bad = await _do(inventory.set_policy, body.get("allowed", []), body.get("prohibited", []), by=str(session.get("user_id")))
        if bad is not None:
            return bad
        await audit.record(request, session, "inventory_policy", "software", version=found["version"])
        return _ok(found)

    return router
