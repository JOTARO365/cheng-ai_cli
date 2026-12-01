"""The levels of work the AI may approve by itself.

    GET  /api/v1/auto
    POST /api/v1/auto/level        {level: 0..3, auto_look}
    POST /api/v1/auto/computers    {computer_id, username}      ("" for nobody)

Signed-in IT users on this machine; writes need an allowed Origin.  Letting the
AI do more is for the owner, signed in within the last 15 minutes.  An IT
administrator may lower the level or turn it off at any time.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.ai import service as ai
from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.server.monitor_api import IT_ROLES
from floormon.server.work_api import _fresh, _plain
from floormon.work import auto, rules
from floormon.work.rules import WorkError

log = logging.getLogger(__name__)

USED_SHOWN = 20


def create_router(*, approval: auto.AutoApproval, remote: Callable[[], Any],
                  staff: Callable[[], list[dict]], verifier: Any,
                  allowed_origins: frozenset[str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/auto")

    def _refuse(request: Request, *, write: bool):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return None, _err("forbidden", "IT sign-in required", 403)
        if write:
            if not is_origin_allowed(request.headers.get("origin"), allowed_origins):
                return None, _err("forbidden", "Origin not allowed for write routes", 403)
            if session.get("role") not in rules.APPROVER_ROLES:
                return None, _err("not_an_approver", "an administrator does this", 403)
        return session, None

    async def _do(call: Any, *args: Any) -> tuple[Any, JSONResponse | None]:
        try:
            return await asyncio.to_thread(call, *args), None
        except WorkError as exc:
            return None, _err(exc.code, f"auto: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("auto: failed: %s", type(exc).__name__)
            return None, _err("store_error", "the data store cannot be used", 500)

    def _view() -> dict:
        state = approval.settings()
        service = remote()
        computers = []
        if service is not None and service.ready():
            computers = [{"computer_id": c["computer_id"], "name": c["name"], "online": c["online"],
                          "enrolled": c["enrolled"],
                          "user": state["computers"].get(str(c["computer_id"]), "")}
                         for c in service.computers() if c["enrolled"] or c["code_waiting"]]
        return {"level": state["level"], "auto_look": state["auto_look"],
                "changed_by": state["changed_by"], "changed_at": state["changed_at"],
                "last_problem": state["last_problem"], "stale": state["stale"],
                "used": state["used"][-USED_SHOWN:][::-1], "computers": computers,
                "staff": staff(), "levels": auto.usable_levels(), "never": auto.never_automatic(),
                "per_computer_day": auto.PER_COMPUTER_DAY, "per_day": auto.PER_DAY,
                "looks_per_hour": auto.LOOKS_PER_HOUR}

    async def _shown(session: dict) -> JSONResponse:
        found, bad = await _do(_view)
        if bad is not None:
            return bad
        role = str(session.get("role"))
        return _ok(_plain({**found, "provider": ai.active_state(auto.ACTOR),
                           "can_raise": role in ai.OWNERS,
                           "can_change": role in rules.APPROVER_ROLES}))

    @router.get("")
    async def look(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        return refused or await _shown(session)

    @router.post("/level")
    async def level(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        wanted, looks = body.get("level"), body.get("auto_look")
        more, bad = await _do(approval.raises, wanted, looks)
        if bad is not None:
            return bad
        if more:
            if session.get("role") not in ai.OWNERS:
                return _err("owner_only", "only the owner lets the AI do more", 403)
            if not _fresh(session):
                return _err("sign_in_again", "sign in again to change this", 403)
        done, bad = await _do(approval.set_level, str(session.get("user_id")), wanted, looks)
        if bad is not None:
            return bad
        await audit.record(request, session, "auto_level", str(done["level"]),
                           level=done["level"], auto_look=done["auto_look"])
        return await _shown(session)

    @router.post("/computers")
    async def assign(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        computer, username = body.get("computer_id"), body.get("username")
        if username and not _fresh(session):
            return _err("sign_in_again", "sign in again to change this", 403)
        _, bad = await _do(approval.assign, computer, username)
        if bad is not None:
            return bad
        await audit.record(request, session, "auto_computer", str(computer), user=username)
        return await _shown(session)

    return router
