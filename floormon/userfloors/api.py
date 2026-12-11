"""/api/v1/floorplans — create, edit and delete the user's own floor plans.

Every route needs an it_admin session AND a browser on this machine: plans hold
real network addresses, so they are never served through a tunnel or proxy.
Write routes also need an allowed Origin.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import logging
import time
from typing import Any, Callable

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from floormon.ai.service import OWNERS
from floormon.hardening import switches
from floormon.origin import is_origin_allowed
from floormon.probes import lan_scan
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok
from floormon.userfloors import draft
from floormon.userfloors.model import DEVICE_TYPES, PlanError, parse_plan
from floormon.userfloors.monitor import FloorService

log = logging.getLogger(__name__)

MAX_PLAN_BYTES = 512 * 1024
MAX_DRAFT_BODY = draft.MAX_IMAGE_BYTES * 4 // 3 + 4096
SCAN_REUSE_SEC = 15       # a second scan this soon returns the same list


async def _read_json(request: Request, limit: int) -> tuple[Any, JSONResponse | None]:
    """Read a JSON object body without ever buffering more than `limit` bytes."""
    if not request.headers.get("content-type", "").startswith("application/json"):
        return None, _err("bad_request", "Content-Type must be application/json", 415)
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit:
            return None, _err("too_large", "request body is too large", 413)
    try:
        value = json.loads(bytes(body))
    except (ValueError, RecursionError):
        return None, _err("bad_request", "body is not valid JSON", 400)
    if not isinstance(value, dict):
        return None, _err("bad_request", "body must be a JSON object", 400)
    return value, None


def create_router(
    service: FloorService,
    *,
    verifier: Any,
    allowed_origins: frozenset[str],
    vision: draft.Vision | None = None,
    may_forget_mac: Callable[[dict], bool] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/floorplans")
    drafting = asyncio.Lock()   # one AI run at a time (cost and memory)
    scanning = asyncio.Lock()   # one network scan at a time
    last_scan: dict = {}

    async def _keep_mac(session: dict) -> bool:
        """Taking a device off a plan clears its remembered MAC only for someone who may clear MACs."""
        if session.get("role") == "owner":
            return False
        return may_forget_mac is None or not await asyncio.to_thread(may_forget_mac, session)

    def _refuse(request: Request, *, write: bool) -> tuple[dict | None, JSONResponse | None]:
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "floor plans are only available on this machine", 403)
        session = verifier.verify(request)
        allowed = ("admin", "owner", "it_admin") if write else ("admin", "owner", "it_admin",
                                                               "it_staff")
        if session is None or session.get("role") not in allowed:
            return None, _err("forbidden", "it_admin sign-in required", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    def _invalid(exc: PlanError) -> JSONResponse:
        return JSONResponse(
            {"v": 1, "error": {"code": "invalid_plan", "msg": str(exc)[:2000],
                               "details": exc.errors[:50]}},
            status_code=400)

    def _unknown() -> JSONResponse:
        return _err("not_found", "no such floor plan", 404)

    @router.get("")
    async def list_plans(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        if refused:
            return refused
        plans = []
        for floor_id in service.files.ids():
            try:
                data = service.files.load(floor_id).data
            except PlanError:
                plans.append({"id": floor_id, "name": floor_id, "broken": True})
                continue
            plans.append({"id": floor_id, "name": data["name"], "broken": False,
                          "rooms": len(data["rooms"]), "devices": len(data["devices"])})
        return _ok({"plans": plans, "device_types": list(DEVICE_TYPES),
                    "image_draft": (vision is not None and switches.ai_on()
                                    and session.get("role") in OWNERS),
                    "ai": getattr(vision, "name", None)})

    @router.post("")
    async def create_plan(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_json(request, MAX_PLAN_BYTES)
        if bad:
            return bad
        try:
            floor_id = await service.create(parse_plan(body))
        except PlanError as exc:
            return _invalid(exc)
        log.info("AUDIT floorplan_create id=%s by=%s", floor_id, session.get("user_id"))
        await audit.record(request, session, "floorplan_create", floor_id,
                           name=body.get("name", ""), devices=len(body.get("devices", [])))
        return _ok({"id": floor_id}, status=201)

    @router.post("/draft")
    async def draft_plan(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        if vision is None:
            return _err("no_vision_ai", "no AI that can read pictures is connected", 503)
        if not switches.ai_on():
            return _err("ai_off", "AI is switched off on this system", 503)
        # The picture goes to a personal ChatGPT sign-in, which answers its owner only
        # (the same rule floormon.ai.service applies to every subscription).
        if session.get("role") not in OWNERS:
            return _err("owner_only", "only the owner can use this AI", 403)
        body, bad = await _read_json(request, MAX_DRAFT_BODY)
        if bad:
            return bad
        # The picture leaves this machine: the person must say yes each time.
        if body.get("consent") is not True:
            return _err("consent_required", "confirm sending the picture to the AI", 400)
        try:
            image = base64.b64decode(str(body.get("image", "")), validate=True)
            mime = draft.image_mime(image)
        except (binascii.Error, ValueError) as exc:   # DraftError is a ValueError
            return _err("bad_image", str(exc)[:200], 400)
        if drafting.locked():
            return _err("busy", "another drawing is still running", 429)
        async with drafting:
            log.info("AUDIT floorplan_image_sent by=%s ai=%s mime=%s bytes=%d sha256=%s",
                     session.get("user_id"), getattr(vision, "name", "?"), mime,
                     len(image), hashlib.sha256(image).hexdigest())
            await audit.record(request, session, "floorplan_image_sent",
                               getattr(vision, "name", "?"), bytes=len(image),
                               sha256=hashlib.sha256(image).hexdigest())
            try:
                result = await run_in_threadpool(draft.draft_from_image, vision, image)
            except draft.DraftError as exc:
                return _err(exc.code, str(exc)[:500], 502)
            except Exception as exc:   # provider errors must not leak details
                log.warning("floorplan draft: AI call failed: %s", exc)
                return _err("draft_failed", "the AI request failed", 502)
        return _ok(result)

    @router.post("/lan-scan")
    async def scan_network(request: Request) -> JSONResponse:
        """Devices on this computer's network, for dragging onto a plan."""
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        async with scanning:
            if not last_scan or time.monotonic() - last_scan["at"] > SCAN_REUSE_SEC:
                try:
                    result = await run_in_threadpool(lan_scan.scan_lan)
                except lan_scan.LanScanError as exc:
                    return _err("scan_unavailable", str(exc), 503)
                except Exception as exc:  # system call failures must not leak details
                    log.warning("lan scan failed: %s: %s", type(exc).__name__, exc)
                    return _err("scan_failed", "the network scan failed", 502)
                last_scan.update(at=time.monotonic(), result=result)
                log.info("AUDIT lan_scan by=%s network=%s found=%d",
                         session.get("user_id"), result["network"], len(result["devices"]))
                await audit.record(request, session, "lan_scan", result["network"],
                                   found=len(result["devices"]))
        return _ok(last_scan["result"])

    @router.get("/{floor_id}")
    async def get_plan(floor_id: str, request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        try:
            return _ok({"id": floor_id, "plan": service.files.load(floor_id).data})
        except KeyError:
            return _unknown()
        except PlanError as exc:
            return _invalid(exc)

    @router.put("/{floor_id}")
    async def update_plan(floor_id: str, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_json(request, MAX_PLAN_BYTES)
        if bad:
            return bad
        try:
            await service.update(floor_id, parse_plan(body), keep_mac=await _keep_mac(session))
        except KeyError:
            return _unknown()
        except PlanError as exc:
            return _invalid(exc)
        log.info("AUDIT floorplan_update id=%s by=%s", floor_id, session.get("user_id"))
        await audit.record(request, session, "floorplan_update", floor_id,
                           name=body.get("name", ""), devices=len(body.get("devices", [])))
        return _ok({"id": floor_id})

    @router.delete("/{floor_id}")
    async def delete_plan(floor_id: str, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        try:
            await service.delete(floor_id, keep_mac=await _keep_mac(session))
        except KeyError:
            return _unknown()
        log.info("AUDIT floorplan_delete id=%s by=%s", floor_id, session.get("user_id"))
        await audit.record(request, session, "floorplan_delete", floor_id)
        return _ok({"id": floor_id})

    def _floor_file(floor_id: str, request: Request, name: str, media_type: str):
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        try:
            return FileResponse(str(service.files.path(floor_id) / name), media_type=media_type)
        except KeyError:
            return _unknown()

    @router.get("/{floor_id}/floor.cub")
    async def floor_cub(floor_id: str, request: Request):
        return _floor_file(floor_id, request, "floor.cub", "text/plain; charset=utf-8")

    @router.get("/{floor_id}/floor.json")
    async def floor_json(floor_id: str, request: Request):
        return _floor_file(floor_id, request, "floor.json", "application/json")

    return router
