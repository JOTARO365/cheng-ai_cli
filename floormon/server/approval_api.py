"""Requests for actions that need an approval (docs/APPROVALS.md): the list, asking, deciding.

    GET  /api/v1/approval-requests                 the newest, each with what this person may do
    POST /api/v1/approval-requests                 {action, args, target}  (IT staff)
    POST /api/v1/approval-requests/step-up         {password}  sign in again for an R2 approval
    POST /api/v1/approval-requests/{id}/approve    {seen_hash}
    POST /api/v1/approval-requests/{id}/reject

Nothing here carries an action out: it only records who agreed to what.  The approver's click is tied
to the hash of what was shown (``seen_hash``), the page is built from the arguments by the action's
own template, and what a language model wrote is not part of it.  Signed-in users on this machine;
writes need an allowed Origin.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.accounts.service import AccountError
from floormon.approvals import registry
from floormon.approvals.service import APPROVERS, STEP_UP_SEC, ApprovalError, Approvals
from floormon.authz.core import TARGET_ARG, Authz, AuthzError
from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object

log = logging.getLogger(__name__)

SEE_ROLES = ("it_staff", "it_admin", "owner")


def _text(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime) else value


def _catalog(role: str) -> list[dict]:
    """The actions this role may ask for, for the request form."""
    return [{"action": a.action_type, "risk": a.risk, "shown": list(a.shown), "target_arg": TARGET_ARG.get(a.action_type, "")}
            for a in registry.ACTIONS.values() if role in a.requesters]


def create_router(*, approvals: Approvals, accounts: Any, verifier: Any, allowed_origins: frozenset[str],
                  authz: Authz | None = None,
                  clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> APIRouter:
    router = APIRouter(prefix="/api/v1/approval-requests")
    stepped: dict[str, datetime] = {}                       # session -> when the password was given again

    def _refuse(request: Request, *, write: bool):
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in SEE_ROLES:
            return None, _err("forbidden", "IT or owner sign-in required", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    async def _do(call: Any, *args: Any, **kwargs: Any) -> tuple[Any, JSONResponse | None]:
        try:
            return await asyncio.to_thread(lambda: call(*args, **kwargs)), None
        except ApprovalError as exc:
            return None, _err(exc.code, f"approval: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("approval-requests: failed: %s", type(exc).__name__)
            return None, _err("store_error", "the data store cannot be used", 500)

    def _step_up_at(session: dict) -> datetime | None:
        """The later of signing in and giving the password again, for this session."""
        found = [stepped.get(str(session.get("session_id")))]
        try:
            since = datetime.fromisoformat(str(session.get("since")))
            found.append(since if since.tzinfo else since.replace(tzinfo=timezone.utc))
        except ValueError:
            pass
        found = [f for f in found if f is not None]
        return max(found) if found else None

    def _view(card: dict, session: dict) -> dict:
        me, role = str(session.get("user_id")), str(session.get("role"))
        risk = card["risk"]
        mine = card["asked_by"] == me
        blocked = ""
        if card["status"] != "open":
            blocked = card["status"]
        elif role not in APPROVERS[risk]:
            blocked = "not_an_approver"
        elif risk == registry.R3 and mine:
            blocked = "self_approval"
        elif me in card["approvers"]:
            blocked = "already_approved"
        stepped_at = _step_up_at(session)
        fresh = stepped_at is not None and clock() - stepped_at <= timedelta(seconds=STEP_UP_SEC)
        return {**{k: _text(v) for k, v in card.items()}, "mine": mine, "blocked": blocked,
                "needs_step_up": risk == registry.R2 and not blocked and not fresh}

    @router.get("")
    async def look(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        if refused:
            return refused
        ready, bad = await _do(approvals.ready)
        if bad is not None or not ready:
            return _ok({"ready": False, "requests": []})
        cards, bad = await _do(approvals.board, 60)
        if bad is not None:
            return bad
        return _ok({"ready": True, "me": {"sub": session.get("user_id"), "role": session.get("role")},
                    "actions": _catalog(str(session.get("role"))), "requests": [_view(c, session) for c in cards]})

    @router.post("")
    async def ask(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        if session.get("role") not in registry.IT_ROLES:
            return _err("not_allowed_requester", "IT staff ask for these", 403)
        body, bad = await _read_object(request)
        if bad:
            return bad
        action = body.get("action")
        args, target = body.get("args"), ""
        if authz is not None and isinstance(args, dict) and action in TARGET_ARG and TARGET_ARG[action] in args:
            try:                                   # what was typed becomes one known id, and the id is what is shown
                target = await asyncio.to_thread(authz.resolve, action, args[TARGET_ARG[action]])
            except AuthzError as exc:
                return _err("target_" + exc.code, f"approval: target_{exc.code}", exc.status)
            args = {**args, TARGET_ARG[action]: target.split(":", 1)[1]}
        made, bad = await _do(approvals.request, requester_sub=str(session.get("user_id")), requester_kind="human",
                              requester_role=str(session.get("role")), action_type=action,
                              args=args, target_ref=target)
        if bad is not None:
            return bad
        await audit.record(request, session, "approval_requested", made["approval_id"],
                           kind=made["action_type"], risk=made["risk"])
        return _ok({"approval_id": made["approval_id"], "risk": made["risk"]}, status=201)

    @router.post("/step-up")
    async def step_up(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        try:
            await asyncio.to_thread(accounts.confirm_password, session.get("user_id"), body.get("password"))
        except AccountError as exc:
            return _err(exc.code, f"sign-in: {exc.code}", exc.status)
        stepped[str(session.get("session_id"))] = clock()
        await audit.record(request, session, "approval_step_up", str(session.get("user_id")))
        return _ok({"seconds": STEP_UP_SEC})

    @router.post("/{approval_id}/approve")
    async def approve(approval_id: str, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request, "seen_hash")
        if bad:
            return bad
        done, bad = await _do(approvals.approve, approval_id, approver_sub=str(session.get("user_id")),
                              approver_role=str(session.get("role")), seen_hash=body.get("seen_hash"),
                              step_up_at=_step_up_at(session))
        if bad is not None:
            return bad
        await audit.record(request, session, "approval_approved", approval_id, enough=done["enough"])
        return _ok(done)

    @router.post("/{approval_id}/reject")
    async def reject(approval_id: str, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        _, bad = await _do(approvals.reject, approval_id, by=str(session.get("user_id")),
                           role=str(session.get("role")))
        if bad is not None:
            return bad
        await audit.record(request, session, "approval_rejected", approval_id)
        return _ok({"approval_id": approval_id, "rejected": True})

    return router
