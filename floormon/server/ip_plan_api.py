"""The "IP plan" page (SET-IP).

    GET  /api/v1/ip/plan            the plan, what may be chosen, how full each range is
    PUT  /api/v1/ip/plan            {rev, networks, ranges}: save the whole plan
    POST /api/v1/ip/plan/try        {networks, ranges, device_id, ip}: judge one device against a plan that is not saved yet
    POST /api/v1/ip/plan/suggest    {id, rev}: a free address of a saved range
    PUT  /api/v1/ip/plan/alerts     {on}: the owner switches the plan's warnings on or off

Signed-in IT users on this machine; writes also need an allowed Origin.  Only the owner, or an IT account the owner granted, saves.  Nothing here changes
anything on the network or on a device.  The warnings themselves are devices/ip_watch.py.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
from typing import Any, Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.accounts.service import DEPARTMENTS
from floormon.assets import plan as asset_plan
from floormon.devices import ip_plan
from floormon.devices.ip_watch import IpWatch
from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.server.monitor_api import IT_ROLES

log = logging.getLogger(__name__)


def create_router(*, book: ip_plan.IpPlanBook, devices: Callable[[], list[dict]], verifier: Any, allowed_origins: frozenset[str],
                  granted: Callable[[], dict] | None = None, ask: Callable[[str], str | None] = lambda ip: None,
                  watch: IpWatch | None = None, can_tell: Callable[[], bool] = lambda: False) -> APIRouter:
    """*devices*: the devices on the floor plans as {id, name, kind, room, dept, ot, ip}.  *granted*: who the owner gave the right to (None: only the owner)."""
    router = APIRouter(prefix="/api/v1/ip/plan")

    def _refuse(request: Request, *, write: bool):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return None, _err("forbidden", "IT sign-in required", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    async def _may_edit(session: dict) -> bool:
        if session.get("role") == "owner":
            return True
        if granted is None:
            return False
        try:
            return session.get("user_id") in await asyncio.to_thread(granted)
        except Exception as exc:  # noqa: BLE001 - unreadable grants: only the owner
            log.warning("ip plan: grants unreadable: %s", type(exc).__name__)
            return False

    async def _do(work: Callable[[], Any]) -> tuple[Any, JSONResponse | None]:
        try:
            return await asyncio.to_thread(work), None
        except ip_plan.PlanError as exc:
            return None, _err(exc.code, f"ip plan: {exc.code} {exc.detail}".strip(), exc.status)
        except asset_plan.AssetError as exc:
            return None, _err(exc.code, f"ip plan: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001 - e.g. the database is unreachable
            log.warning("ip plan failed: %s", type(exc).__name__)
            return None, _err("store_error", "the data store cannot be used", 500)

    def _shown() -> dict:
        saved, found = book.get(), devices()
        usage = {r["id"]: r for r in asset_plan.check(ip_plan.as_asset_ranges(saved), found)["ranges"]}
        for r in saved["ranges"]:
            use = usage.get(r["id"])
            r.update({k: use[k] for k in ("size", "used", "free")} if use else {})
        rooms = sorted({d["room"] for d in found if d.get("room")} | {r["room"] for r in saved["ranges"] if r["room"]})
        return {**saved, "options": {"rooms": rooms, "depts": list(DEPARTMENTS), "types": list(ip_plan.TYPES),
                                     "devices": [{k: d.get(k, "") for k in ("id", "name", "kind", "room", "dept", "ip")} for d in found]}}

    async def _page(session: dict) -> JSONResponse:
        shown, bad = await _do(_shown)
        if bad is not None:
            return bad
        alerts = None
        if watch is not None:
            alerts, bad = await _do(lambda: {**watch.status(), "channel": bool(can_tell())})
            if bad is not None:
                alerts = None                       # the plan still opens when the warnings cannot be looked at
            else:
                alerts["can_switch"] = session.get("role") == "owner"
        return _ok({**shown, "can_edit": await _may_edit(session), "alerts": alerts})

    @router.get("")
    async def look(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        return refused if refused else await _page(session)

    @router.put("")
    async def save(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        if not await _may_edit(session):
            return _err("not_an_approver", "the owner, or an account the owner granted, does this", 403)
        body, bad = await _read_object(request)
        if bad:
            return bad
        done, bad = await _do(lambda: book.save(body.get("rev"), body))
        if bad is not None:
            return bad
        await audit.record(request, session, "ip_plan_save", f"rev-{done['rev']}", networks=len(done["networks"]), ranges=len(done["ranges"]))
        return await _page(session)

    @router.put("/alerts")
    async def alerts(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        if session.get("role") != "owner":
            return _err("owner_only", "only the owner switches warnings", 403)
        body, bad = await _read_object(request)
        if bad:
            return bad
        on = body.get("on")
        if watch is None or not isinstance(on, bool):
            return _err("bad_request", "on must be true or false", 400)
        _, bad = await _do(lambda: watch.switch(on))
        if bad is not None:
            return bad
        await audit.record(request, session, "ip_plan_alerts", "on" if on else "off")
        return await _page(session)

    @router.post("/try")
    async def try_one(request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad

        def work() -> dict:
            draft = ip_plan.checked(body)
            found = devices()
            device = next((d for d in found if d["id"] == body.get("device_id")), None)
            if device is None:
                raise ip_plan.PlanError("no_device", status=404)
            try:
                ip = str(ipaddress.IPv4Address(str(body.get("ip", "")).strip()))
            except ValueError:
                raise ip_plan.PlanError("bad_address") from None
            verdict = ip_plan.judge(draft, device, ip, {d["ip"] for d in found if d.get("ip") and d["id"] != device["id"]} | {ip})
            return {**verdict, "shared_with": [d["name"] for d in found if d.get("ip") == ip and d["id"] != device["id"]]}

        verdict, bad = await _do(work)
        return bad if bad is not None else _ok(verdict)

    @router.post("/suggest")
    async def suggest(request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad

        def work() -> dict:
            saved = book.get()
            item = next((r for r in ip_plan.as_asset_ranges(saved) if r["id"] == body.get("id")), None)
            if item is None or body.get("rev") != saved["rev"]:
                raise ip_plan.PlanError("changed_meanwhile", status=409)
            return asset_plan.suggest(item, devices(), ask)

        found, bad = await _do(work)
        return bad if bad is not None else _ok(found)

    return router
