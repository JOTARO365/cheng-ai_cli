"""Policy preview over HTTP (T-21/T-23; docs/SETUP_POLICY.md).

    POST /api/v1/setup/policy/preview   {text, confirmed?: [item ids]}  → what the text compiles to, what is refused and why, what is wider than the default,
                                         and the `policy.yaml` that would result if only the confirmed items were applied.

An IT administrator on this machine only.  This is a PREVIEW: nothing is saved and nothing is sent to any model.  Writing a policy as a versioned config that
others read is not built yet.  The text is only matched against fixed sentence shapes (floormon/setup/policy); it is never interpreted."""
from __future__ import annotations

import asyncio
from typing import Any, Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.origin import is_origin_allowed
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.setup.policy import DEFAULT_TOOLS, LEVELS, PROVIDERS, compile_policy, to_policy, validate

TEXT_MAX = 20000


def create_router(*, verifier: Any, allowed_origins: frozenset[str], known_tools: Callable[[], frozenset[str]], known_clis: Callable[[], frozenset[str]],
                  known_departments: Callable[[], frozenset[str]]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/setup/policy")

    @router.post("/preview")
    async def preview(request: Request) -> JSONResponse:
        if not _is_direct_local_browser(request):
            return _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") != "it_admin":
            return _err("forbidden", "IT administrator sign-in required", 403)
        if not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return _err("forbidden", "Origin not allowed for write routes", 403)
        body, bad = await _read_object(request)
        if bad:
            return bad
        text, confirmed = body.get("text"), body.get("confirmed", [])
        if not isinstance(text, str) or len(text) > TEXT_MAX or not isinstance(confirmed, list) or len(confirmed) > 200 or not all(isinstance(c, str) and len(c) < 120 for c in confirmed):
            return _err("bad_request", "text and confirmed must be text", 400)
        compiled = await asyncio.to_thread(compile_policy, text, known_tools=known_tools(), known_clis=known_clis(), known_departments=known_departments())
        policy = validate(to_policy(compiled, set(confirmed)))
        return _ok({"departments": compiled.departments, "labels": compiled.labels, "rejected": compiled.rejected, "wider": compiled.wider, "policy": policy,
                    "applies": False, "defaults": {"tools": sorted(DEFAULT_TOOLS), "levels": list(LEVELS), "providers": list(PROVIDERS)}})

    return router
