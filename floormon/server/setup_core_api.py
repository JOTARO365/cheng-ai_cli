"""First-run setup and versioned configuration.

    GET  /api/v1/setup/state                      {needs_owner}                     no sign-in, this computer only
    POST /api/v1/setup/claim                      {token, username, name, password} no sign-in, this computer only,
                                                  only while there is no active owner
    GET  /api/v1/config                           the names                         IT roles
    GET  /api/v1/config/{name}/history            versions, newest first            IT roles
    GET  /api/v1/config/{name}/diff?a=&b=         what differs between two          IT roles
    POST /api/v1/config/{name}/rollback           {version}                         administrator or owner

The two sign-in-free routes take only a browser on this computer with an allowed Origin, and answer
identically for every wrong token.  Once an owner exists they refuse.  See floormon/setup/bootstrap.py.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.setup.bootstrap import Bootstrap, SetupError
from floormon.setup.config_store import ConfigError, ConfigStore

log = logging.getLogger(__name__)
SEE = ("it_staff", "it_admin", "owner")
CHANGE = ("it_admin", "owner")


def create_router(*, boot: Bootstrap, config: ConfigStore, verifier: Any, allowed_origins: frozenset[str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1")

    def _local(request: Request, *, write: bool):
        if not _is_direct_local_browser(request):
            return _err("local_only", "only available on this machine", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return _err("forbidden", "Origin not allowed for write routes", 403)
        return None

    def _session(request: Request, roles: tuple[str, ...], *, write: bool):
        refused = _local(request, write=write)
        if refused:
            return None, refused
        who = verifier.verify(request)
        if who is None or who.get("role") not in roles:
            return None, _err("forbidden", "sign-in with the right role required", 403)
        return who, None

    async def _do(call, *args):
        try:
            return await asyncio.to_thread(call, *args), None
        except (SetupError, ConfigError) as exc:
            return None, _err(exc.code, f"setup: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("setup: failed: %s", type(exc).__name__)
            return None, _err("store_error", "the data store cannot be used", 500)

    @router.get("/setup/state")
    async def state(request: Request) -> JSONResponse:
        refused = _local(request, write=False)
        if refused:
            return refused
        needs, bad = await _do(boot.needs_owner)
        return bad if bad is not None else _ok({"needs_owner": bool(needs)})

    @router.post("/setup/claim")
    async def claim(request: Request) -> JSONResponse:
        refused = _local(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        made, bad = await _do(boot.claim, body.get("token"), body.get("username"), body.get("name"), body.get("password"))
        if bad is not None:
            return bad
        await audit.record(request, None, "setup_owner_claimed", made["username"])
        return _ok({"username": made["username"]}, status=201)

    @router.get("/config")
    async def names(request: Request) -> JSONResponse:
        _, refused = _session(request, SEE, write=False)
        return refused or _ok({"names": config.names()})

    @router.get("/config/{name}/history")
    async def history(name: str, request: Request) -> JSONResponse:
        _, refused = _session(request, SEE, write=False)
        if refused:
            return refused
        rows, bad = await _do(config.history, name)
        return bad if bad is not None else _ok({"versions": rows})

    @router.get("/config/{name}/diff")
    async def diff(name: str, request: Request, a: int = 0, b: int = 0) -> JSONResponse:
        _, refused = _session(request, SEE, write=False)
        if refused:
            return refused
        found, bad = await _do(config.diff, name, a, b)
        return bad if bad is not None else _ok(found)

    @router.post("/config/{name}/rollback")
    async def rollback(name: str, request: Request) -> JSONResponse:
        who, refused = _session(request, CHANGE, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        version = body.get("version")
        if type(version) is not int:
            return _err("bad_request", "which version", 400)
        number, bad = await _do(config.rollback, name, version, str(who.get("user_id")))
        if bad is not None:
            return bad
        await audit.record(request, who, "config_rollback", name, restored=version, version=number)
        return _ok({"version": number, "changed": number is not None})

    return router
