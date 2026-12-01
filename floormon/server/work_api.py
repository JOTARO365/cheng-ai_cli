"""Tickets and work orders for IT staff.

    GET  /api/v1/tickets[?closed=1]   POST /api/v1/tickets   POST /api/v1/tickets/{id}
    GET  /api/v1/workorders           POST /api/v1/workorders
    GET  /api/v1/workorders/{id}      POST /api/v1/workorders/{id}

Signed-in IT users on this machine; writes also need an allowed Origin.  The
audit log gets the numbers and which fields changed, never the written text.
Mounted before the mock routes, which these replace.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, Callable
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object
from floormon.server.monitor_api import IT_ROLES, device_rows
from floormon.work import rules
from floormon.work.repo import MemoryRepo, PgRepo
from floormon.work.service import WorkService

log = logging.getLogger(__name__)


def build_service(store: Any, floor_data: dict, user_floors: Any,
                  accounts: Any = None) -> WorkService:
    """Tickets live in the same database as the store, or in memory with the lab store."""
    pool = getattr(store, "pool", None)

    def incident(incident_id: str):
        try:
            return store.get_incident(UUID(incident_id))
        except ValueError:
            return None

    def people() -> list[dict]:
        return [{"username": u["username"], "name": u["name"]}
                for u in accounts.repo.list_users()
                if u["status"] == "active" and u["role"] in IT_ROLES]

    return WorkService(
        PgRepo(pool) if pool is not None else MemoryRepo(),
        devices=lambda: device_rows(floor_data, user_floors, store),
        links=lambda: list(floor_data.get("links", [])),
        incident=incident, people=people if accounts is not None else None)


def _plain(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _listed(work: Callable, *args: Any) -> tuple[list, bool]:
    """(rows, ready).  Without the tables the page explains what to do instead of failing."""
    try:
        return work(*args), True
    except rules.WorkError as exc:
        if exc.code != "db_update_needed":
            raise
        return [], False


def create_router(*, service: WorkService, verifier: Any,
                  allowed_origins: frozenset[str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1")

    def _refuse(request: Request, *, write: bool) -> tuple[dict | None, JSONResponse | None]:
        if not _is_direct_local_browser(request):
            return None, _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return None, _err("forbidden", "IT sign-in required", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return None, _err("forbidden", "Origin not allowed for write routes", 403)
        return session, None

    async def _do(work: Callable, *args: Any) -> tuple[Any, JSONResponse | None]:
        try:
            return await asyncio.to_thread(work, *args), None
        except rules.WorkError as exc:
            return None, _err(exc.code, f"tickets: {exc.code}", exc.status)
        except Exception as exc:  # noqa: BLE001 - e.g. the database is unreachable
            log.warning("work: store failed: %s", type(exc).__name__)
            return None, _err("store_error", "the data store cannot be used", 500)

    @router.get("/tickets")
    async def tickets(request: Request, closed: int = 0) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused

        def read() -> dict:
            rows, ready = _listed(service.tickets, bool(closed))
            return {"ready": ready, "tickets": rows, "people": service.people(),
                    "devices": service.device_choices(), "sla_hours": rules.SLA_HOURS}

        found, bad = await _do(read)
        return bad if bad is not None else _ok(_plain(found))

    @router.post("/tickets")
    async def open_ticket(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        done, bad = await _do(service.open_ticket, str(session.get("user_id")), body)
        if bad is not None:
            return bad
        ticket, created = done
        if created:
            await audit.record(request, session, "ticket_create", str(ticket["ticket_id"]),
                               priority=ticket["priority"], incident=ticket["incident_id"])
        return _ok(_plain({"ticket": ticket, "created": created}), status=201 if created else 200)

    @router.post("/tickets/{ticket_id}")
    async def change_ticket(ticket_id: int, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        done, bad = await _do(service.change_ticket, ticket_id, body)
        if bad is not None:
            return bad
        ticket, changed = done
        if changed:
            await audit.record(request, session, "ticket_update", str(ticket_id),
                               changed=",".join(changed), status=ticket["status"])
        return _ok(_plain({"ticket": ticket}))

    @router.get("/workorders")
    async def orders(request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused

        def read() -> dict:
            rows, ready = _listed(service.orders)
            return {"ready": ready, "workorders": rows}

        found, bad = await _do(read)
        return bad if bad is not None else _ok(_plain(found))

    @router.get("/workorders/{wo_id}")
    async def order(wo_id: int, request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        found, bad = await _do(service.order, wo_id)
        return bad if bad is not None else _ok(_plain({"workorder": found}))

    @router.post("/workorders")
    async def open_order(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        done, bad = await _do(service.open_order, str(session.get("user_id")),
                              body.get("ticket_id"))
        if bad is not None:
            return bad
        found, created = done
        if created:
            await audit.record(request, session, "workorder_create", str(found["wo_id"]),
                               ticket=found["ticket_id"])
        return _ok(_plain({"workorder": found, "created": created}),
                   status=201 if created else 200)

    @router.post("/workorders/{wo_id}")
    async def change_order(wo_id: int, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        done, bad = await _do(service.change_order, str(session.get("user_id")), wo_id, body)
        if bad is not None:
            return bad
        found, what = done
        await audit.record(request, session, "workorder_update", str(wo_id), changed=what,
                           status=found["status"],
                           despite=",".join(found["body"]["closed_despite"]))
        return _ok(_plain({"workorder": found}))

    return router
