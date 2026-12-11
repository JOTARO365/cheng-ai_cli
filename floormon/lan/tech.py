"""Field work from a phone: IT staff and their work orders, on the staff door.

    GET  /tech                              the page (the order or device is in the #fragment)
    POST /api/tech/login  /api/tech/logout  {username, password}
    GET  /api/tech/me
    GET  /api/tech/orders                   open work orders
    GET  /api/tech/orders/{wo_id}
    POST /api/tech/orders/{wo_id}           {version, step | report | status, confirm?}
    POST /api/tech/orders/{wo_id}/approval  {step_index, reason}
    GET  /api/tech/devices/{device_id}      what a QR on a device opens

Off until IT switches the "tech" part on.  Only it_staff and it_admin accounts:
the owner is not accepted here.  Nothing but work orders can be done: no
approving, no settings, no accounts.  A risky step still needs its approval from
the server computer.  Signing in has its own cookie and does not give the staff
pages, nor the other way round.
"""
from __future__ import annotations

from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from floormon.accounts.service import AccountError, AccountService
from floormon.work import notices, rules

COOKIE = "__Host-fm_tech"
ROLES = ("it_staff", "it_admin")
CASES_SHOWN = 5
_ORDER_FIELDS = ("title", "assignee", "device_id", "kind", "room", "floor", "steps", "tools",
                 "impact", "report")


class TechOnly:
    """The account storage as the field page sees it: IT staff, never the owner."""

    def __init__(self, repo: Any) -> None:
        self._repo = repo

    def get_user(self, username: str) -> dict | None:
        user = self._repo.get_user(username)
        return user if user and user["role"] in ROLES else None

    def get_session(self, token_hash: str) -> dict | None:
        session = self._repo.get_session(token_hash)
        return session if session and self.get_user(session["username"]) else None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._repo, name)


def add_routes(app: FastAPI, *, repo: Any, work: Any, shown_parts: Callable[[], dict],
               read: Callable, do: Callable, ok: Callable, error: Callable, record: Callable,
               state: Any = None) -> None:
    accounts = AccountService(TechOnly(repo))

    async def tech(request: Request) -> tuple[dict | None, JSONResponse | None]:
        if not shown_parts()["tech"]:
            return None, error("part_off", "IT has switched this part off", 403)
        who, bad = await do(accounts.session, request.cookies.get(COOKIE))
        if bad is not None:
            return None, bad
        if who is None:
            return None, error("unauthorized", "sign in first", 401)
        if who["must_change"]:
            return None, error("must_change", "set your own password at the server computer", 403)
        return who, None

    def person(who: dict) -> dict:
        return {"name": who["name"], "username": who["username"]}

    @app.post("/api/tech/login")
    async def login(request: Request) -> JSONResponse:
        if not shown_parts()["tech"]:
            return error("part_off", "IT has switched this part off", 403)
        body = await read(request)
        done, bad = await do(accounts.login, body.get("username"), body.get("password"),
                             (request.client.host if request.client else "") or "?")
        if bad is not None:
            if bad.status_code == 401:
                tried = str(body.get("username") or "").strip().lower()
                known, _ = await do(accounts.repo.get_user, tried[:64])
                await record(tried if known else "(unknown)", "login_failed", page="tech")
            return bad
        token, user = done
        await record(user["username"], "login", page="tech")
        reply = ok({**person(user), "must_change": user["must_change"]})
        reply.set_cookie(COOKIE, token, httponly=True, secure=True, samesite="strict", path="/",
                         max_age=12 * 3600)
        return reply

    @app.post("/api/tech/logout")
    async def logout(request: Request) -> JSONResponse:
        who, _ = await do(accounts.session, request.cookies.get(COOKIE))
        if who is not None:
            await do(accounts.logout, request.cookies.get(COOKIE))
            await record(who["username"], "logout", page="tech")
        reply = ok({})
        reply.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
        return reply

    @app.get("/api/tech/me")
    async def me(request: Request) -> JSONResponse:
        who, refused = await tech(request)
        return refused or ok(person(who))

    def open_orders(username: str) -> list[dict]:
        found = [{**o, "mine": o["assignee"] == username} for o in work.orders()
                 if o["status"] not in rules.ORDER_ENDED]
        return sorted(found, key=lambda o: (not o["mine"], -o["wo_id"]))

    @app.get("/api/tech/orders")
    async def orders(request: Request) -> JSONResponse:
        who, refused = await tech(request)
        if refused:
            return refused
        found, bad = await do(open_orders, who["username"])
        return bad if bad is not None else ok({"orders": found})

    def shown(order: dict) -> dict:
        body = order["body"]
        return {"wo_id": order["wo_id"], "ticket_id": order["ticket_id"], "status": order["status"],
                "version": order["version"], "ended": order["status"] in rules.ORDER_ENDED,
                **{k: body.get(k) for k in _ORDER_FIELDS},
                "device_status": order.get("device_status", ""),
                "approvals_on": bool(order.get("approvals_on")),
                "approvals": {str(i): a["state"] for i, a in (order.get("approvals") or {}).items()}}

    @app.get("/api/tech/orders/{wo_id}")
    async def order(wo_id: int, request: Request) -> JSONResponse:
        _, refused = await tech(request)
        if refused:
            return refused
        found, bad = await do(work.order, wo_id)
        return bad if bad is not None else ok({"order": shown(found)})

    @app.post("/api/tech/orders/{wo_id}")
    async def change(wo_id: int, request: Request) -> JSONResponse:
        who, refused = await tech(request)
        if refused:
            return refused
        body = await read(request)
        wanted = {k: body[k] for k in ("version", "step", "report", "status") if k in body}
        # "Anyway" only ever means finishing the order; a risky step is never forced here.
        wanted["confirm"] = body.get("confirm") is True and wanted.get("status") == "done"
        done, bad = await do(work.change_order, who["username"], wo_id, wanted)
        if bad is not None:
            return bad
        found, what = done
        await record(who["username"], "workorder_update", str(wo_id), changed=what,
                     status=found["status"], despite=",".join(found["body"]["closed_despite"]))
        if what == "status" and found["status"] == "escalated" and state is not None:
            notices.send(state, "wo_escalated", {
                "wo": wo_id, "device": found["body"]["device_id"], "by": who["username"]})
        return ok({"order": shown(found)})

    @app.post("/api/tech/orders/{wo_id}/approval")
    async def ask(wo_id: int, request: Request) -> JSONResponse:
        who, refused = await tech(request)
        if refused:
            return refused
        body = await read(request)
        row, bad = await do(work.request_approval, who["username"], wo_id, body.get("step_index"),
                            body.get("reason"))
        if bad is not None:
            return bad
        await record(who["username"], "approval_request", str(row["approval_id"]),
                     workorder=wo_id, step=row["step_key"])
        if state is not None:
            notices.send(state, "approval_requested", {
                "wo": wo_id, "device": row["device_id"], "step": row["step_key"],
                "by": who["username"]})
        found, bad = await do(work.order, wo_id)
        return bad if bad is not None else ok({"order": shown(found)})

    def about(device_id: str) -> dict:
        row = work.device(device_id)
        if row is None:
            raise AccountError("not_found", 404)
        known = work.knowledge
        cases = [] if known is None else [
            {"title": c["title"], "resolution": c["resolution"], "at": c["at"]}
            for c in known.listed()["cases"]
            if c.get("device_id") == device_id and c.get("status") == "reviewed"][:CASES_SHOWN]
        return {"device": {k: row.get(k, "") for k in ("id", "name", "kind", "room", "floor", "ip",
                                                       "status")},
                "orders": [o for o in work.orders()
                           if o["device_id"] == device_id and o["status"] not in rules.ORDER_ENDED],
                "cases": cases}

    @app.get("/api/tech/devices/{device_id}")
    async def device(device_id: str, request: Request) -> JSONResponse:
        _, refused = await tech(request)
        if refused:
            return refused
        found, bad = await do(about, device_id)
        return bad if bad is not None else ok(found)
