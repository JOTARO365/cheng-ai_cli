"""Live monitoring routes: devices, incident history and actions, alert delivery.

    GET  /api/v1/devices                    every monitored device with its status
    GET  /api/v1/incidents/history          incidents of every state, newest first
                                            (?state=active: open and acknowledged only)
    GET  /api/v1/devices/macs               the MAC of each device, when it was learned, who confirmed it (IT)
    POST /api/v1/devices/{id}/mac/confirm   {"mac"}: this is the right machine   (owner, or an IT account the owner granted)
    POST /api/v1/devices/{id}/mac/clear     {"mac"}: forget it, learn the next answer   (same)
    GET  /api/v1/rights/{mac|ip}            who was granted that, or the right to edit the IP plan (owner only)
    PUT  /api/v1/rights/{mac|ip}/{username} {"granted": true|false} (owner only)
    PUT  /api/v1/devices/{id}/ot            mark/unmark a control device (OT); owner and IT admin only
    POST /api/v1/incidents/{id}/ack         someone is looking at it
    POST /api/v1/incidents/{id}/close       close it by hand
    GET  /api/v1/notifications              where alerts go and whether they arrive
    POST /api/v1/notifications/email/test   send a test e-mail now
    GET  /api/v1/auditlog                   who did what (live)

Every route needs a signed-in IT user on this machine (device addresses and the
state of the network are in the replies); writes also need an allowed Origin.
Mounted before the mock routes, so /devices is live whenever this router is used.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.bus import Event as BusEvent
from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok

log = logging.getLogger(__name__)

ACTIVE = ("open", "acknowledged")
IT_ROLES = ("admin", "it_admin", "it_staff", "owner")
HISTORY_MAX = 200


def _when(value: Any) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value or "")


def incident_row(incident: Any, down: set[str]) -> dict:
    """One incident as the viewer shows it; *down* = devices currently DOWN."""
    return {
        "incident_id": str(incident.incident_id),
        "root_device": incident.root_device_id,
        "affected": list(incident.affected),
        "down": [d for d in incident.affected if d in down],
        "status": incident.status,
        "summary": incident.summary,
        "probable_cause": incident.probable_cause,
        "opened_at": _when(incident.opened_at),
        "acknowledged_at": _when(getattr(incident, "acknowledged_at", None)),
        "closed_at": _when(getattr(incident, "closed_at", None)),
    }


def active_incidents(store: Any, limit: int = HISTORY_MAX) -> list:
    return [i for state in ACTIVE for i in store.list_incidents(status=state, limit=limit)]


RIGHTS = {"mac": "mac.manage", "ip": "ip.manage"}          # what the owner can give to an IT account
OT_SETTERS = frozenset({"owner", "it_admin", "admin"})     # "a head and above" among the roles that exist (it_staff is below)


def device_rows(floor_data: dict, user_floors: Any, store: Any) -> list[dict]:
    """Every monitored device: the user's floors first, then the lab floors."""
    statuses = {s.device_id: s for s in store.list_device_statuses()}
    open_for: dict[str, str] = {}
    for incident in active_incidents(store):
        for device_id in incident.affected:
            open_for.setdefault(device_id, str(incident.incident_id))

    rows: list[dict] = []

    def add(device_id: str, **fields: Any) -> None:
        status = statuses.get(device_id)
        rows.append({
            "id": device_id, **fields,
            "status": status.status if status else "UNKNOWN",
            "since": _when(status.since) if status else "",
            "incident_id": open_for.get(device_id, ""),
        })

    own: set[str] = set()
    if user_floors is not None:
        for floor_id in user_floors.files.ids():
            try:
                plan = user_floors.files.load(floor_id).data
            except (ValueError, OSError) as exc:      # PlanError is a ValueError
                log.warning("monitor: floor %s skipped: %s", floor_id, exc)
                continue
            room_at = {tuple(c): r["name"] for r in plan["rooms"] for c in r["cells"]}
            for d in plan["devices"]:
                own.add(d["id"])
                add(d["id"], name=d["name"], kind=d["type"], ip=d["ip"],
                    room=room_at.get(tuple(d["pos"]), ""), floor_id=floor_id,
                    floor=plan["name"], source="user", critical=d["critical"],
                    sleeps=d["sleeps"])

    room_names = {r.get("id"): r.get("name", "") for r in floor_data.get("rooms", [])}
    for d in floor_data.get("devices", []):
        if d.get("id") in own:
            continue
        add(d.get("id"), name=d.get("id"), kind="", ip="",
            room=room_names.get(d.get("room"), d.get("room") or ""), floor_id="",
            floor="", source="lab", critical=bool(d.get("critical")), sleeps=False)
    return rows


async def _gateway_listening(port: int) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 1.0)
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    return True


def create_router(
    *,
    store: Any,
    bus: Any,
    floor_data: dict,
    user_floors: Any,
    verifier: Any,
    allowed_origins: frozenset[str],
    irc_configured: bool = False,
    device_flags: Any = None,
    role_of: Any = None,
    in_conflict: Any = None,
) -> APIRouter:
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

    def _down() -> set[str]:
        return {s.device_id for s in store.list_device_statuses() if s.status == "DOWN"}

    def _store_failed(exc: Exception) -> JSONResponse:
        log.warning("monitor: store query failed: %s: %s", type(exc).__name__, exc)
        return _err("store_error", "the data store cannot be read", 500)

    @router.get("/devices")
    async def devices(request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        try:
            return _ok({"devices": device_rows(floor_data, user_floors, store)})
        except Exception as exc:  # noqa: BLE001 - e.g. the database is unreachable
            return _store_failed(exc)

    async def _may_manage_mac(session: dict) -> bool:
        """The owner always; another IT account only with a grant.  The role is the session's own, so a demoted account loses it at once."""
        role = session.get("role")
        if role == "owner":
            return True
        return role in IT_ROLES and session.get("user_id") in await asyncio.to_thread(device_flags.granted)

    async def _body(request: Request) -> dict:
        try:
            body = await request.json()
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}

    @router.get("/devices/macs")
    async def macs(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        if refused:
            return refused
        if device_flags is None:
            return _ok({"devices": {}, "can_manage": False, "available": False})
        try:
            rows = await asyncio.to_thread(device_flags.mac_rows)
            can = await _may_manage_mac(session)
        except Exception as exc:  # noqa: BLE001 - e.g. the database is unreachable
            return _store_failed(exc)
        busy = in_conflict or (lambda device_id: False)          # the address watch knows before the checker's state does
        return _ok({"devices": {r["device_id"]: {"mac": r["mac"], "state": "ip_conflict" if busy(r["device_id"]) else r["state"], "learned": _when(r["learned"]) if r["learned"] else "",
                                                 "confirmed_by": r["confirmed_by"], "confirmed": _when(r["confirmed"]) if r["confirmed"] else ""}
                                for r in rows}, "can_manage": can, "available": True})

    async def _mac_action(request: Request, device_id: str, action: str) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        if device_flags is None:
            return _err("not_available", "the device table is not in use", 503)
        try:
            if not await _may_manage_mac(session):
                return _err("forbidden", "only the owner, or an account the owner granted, may do this", 403)
            mac = (await _body(request)).get("mac")
            if not isinstance(mac, str) or not mac:
                return _err("bad_request", "send the MAC you are looking at", 400)
            who = str(session.get("user_id") or "?")
            if action == "confirm" and in_conflict is not None and in_conflict(device_id):
                return _err("conflict", "other hardware answers at this address now; clear it or find that machine", 409)
            if action == "confirm":
                done = await asyncio.to_thread(device_flags.confirm_mac, device_id, mac, who)
            else:
                done = await asyncio.to_thread(device_flags.clear_mac, device_id, mac)
        except Exception as exc:  # noqa: BLE001
            return _store_failed(exc)
        if not done:
            return _err("conflict", "the device does not hold that MAC any more; load the page again", 409)
        log.info("AUDIT device_mac_%s device=%s by=%s", action, device_id[:64], who)
        await audit.record(request, session, f"device_mac_{action}", device_id[:64], mac=mac[:17])
        return _ok({"device_id": device_id})

    @router.post("/devices/{device_id}/mac/confirm")
    async def confirm_mac(device_id: str, request: Request) -> JSONResponse:
        return await _mac_action(request, device_id, "confirm")

    @router.post("/devices/{device_id}/mac/clear")
    async def clear_mac(device_id: str, request: Request) -> JSONResponse:
        return await _mac_action(request, device_id, "clear")

    @router.get("/rights/{what}")
    async def right_grants(what: str, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=False)
        if refused:
            return refused
        if session.get("role") != "owner":
            return _err("forbidden", "owner only", 403)
        if what not in RIGHTS:
            return _err("not_found", "no such right", 404)
        if device_flags is None:
            return _err("not_available", "the device table is not in use", 503)
        try:
            return _ok({"granted": await asyncio.to_thread(device_flags.granted, RIGHTS[what])})
        except Exception as exc:  # noqa: BLE001
            return _store_failed(exc)

    @router.put("/rights/{what}/{username}")
    async def set_right_grant(what: str, username: str, request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        if session.get("role") != "owner":
            return _err("forbidden", "owner only", 403)
        if what not in RIGHTS:
            return _err("not_found", "no such right", 404)
        if device_flags is None or role_of is None:
            return _err("not_available", "accounts or the device table are not in use", 503)
        granted = (await _body(request)).get("granted")
        if not isinstance(granted, bool):
            return _err("bad_request", "send {\"granted\": true} or {\"granted\": false}", 400)
        try:
            if granted and await asyncio.to_thread(role_of, username) not in IT_ROLES:
                return _err("bad_request", "only an IT account can be granted this", 400)
            await asyncio.to_thread(device_flags.set_grant, username, granted, str(session.get("user_id") or "?"), RIGHTS[what])
        except Exception as exc:  # noqa: BLE001
            return _store_failed(exc)
        log.info("AUDIT %s_right user=%s granted=%s by=%s", what, username[:32], granted, session.get("user_id"))
        await audit.record(request, session, f"{what}_right", username[:32], granted=granted)
        return _ok({"username": username, "granted": granted})

    @router.put("/devices/{device_id}/ot")
    async def set_ot(device_id: str, request: Request) -> JSONResponse:
        """A control device (OT) is reported at a higher level and never given advice about changing its address.  Setting it is a decision of a head of IT (owner, IT admin):
        an IT staff account may look but not set.  The device must already be known to the relocation checker (it makes the row the first time it sees the device)."""
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        if session.get("role") not in OT_SETTERS:
            return _err("forbidden", "only the owner or an IT admin may set this", 403)
        if device_flags is None:
            return _err("not_available", "the device table is not in use", 503)
        try:
            body = await request.json()
        except ValueError:
            body = None
        value = body.get("ot") if isinstance(body, dict) else None
        if not isinstance(value, bool):
            return _err("bad_request", "send {\"ot\": true} or {\"ot\": false}", 400)
        try:
            found = await asyncio.to_thread(device_flags.set_ot, device_id, value)
        except Exception as exc:  # noqa: BLE001 - e.g. the database is unreachable
            return _store_failed(exc)
        if not found:
            return _err("not_found", "the device is not known to the checker yet", 404)
        log.info("AUDIT device_ot device=%s ot=%s by=%s", device_id[:64], value, session.get("user_id"))
        await audit.record(request, session, "device_ot", device_id[:64], ot=value)
        return _ok({"device_id": device_id, "ot": value})

    @router.get("/incidents/history")
    async def history(request: Request, limit: int = 50, state: str = "") -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        limit = max(1, min(limit, HISTORY_MAX))
        try:
            found = (active_incidents(store) if state == "active"
                     else list(store.list_incidents(status=None, limit=HISTORY_MAX)))
            found.sort(key=lambda i: _when(i.opened_at), reverse=True)
            down = _down()
            return _ok({"incidents": [incident_row(i, down) for i in found[:limit]]})
        except Exception as exc:  # noqa: BLE001
            return _store_failed(exc)

    async def _change(request: Request, incident_id: str, action: str) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        try:
            wanted = UUID(incident_id)
        except ValueError:
            return _err("not_found", "no such incident", 404)
        try:
            incident = store.get_incident(wanted)
            if incident is None:
                return _err("not_found", "no such incident", 404)
            allowed = ("open",) if action == "ack" else ACTIVE
            if incident.status not in allowed:
                return _err("conflict", f"the incident is {incident.status}", 409)
            new_status = "acknowledged" if action == "ack" else "closed"
            store.update_incident(wanted, status=new_status)
            row = incident_row(store.get_incident(wanted), _down())
        except Exception as exc:  # noqa: BLE001
            return _store_failed(exc)
        log.info("AUDIT incident_%s id=%s by=%s", action, wanted, session.get("user_id"))
        await audit.record(request, session, f"incident_{action}", str(wanted),
                           root=row["root_device"] or "", still_down=len(row["down"]))
        kind = "incident_updated" if action == "ack" else "incident_closed"
        event = {"v": 1, "kind": kind, "incident_id": str(wanted), "status": new_status,
                 "affected": row["affected"], "ts": datetime.now(timezone.utc).isoformat()}
        if action == "close":
            event["summary"] = f"ปิดโดยผู้ใช้ {session.get('user_id')}"
        if bus is not None:
            await bus.publish(BusEvent(kind=kind, payload=event))
        return _ok({"incident": row})

    @router.post("/incidents/{incident_id}/ack")
    async def acknowledge(incident_id: str, request: Request) -> JSONResponse:
        return await _change(request, incident_id, "ack")

    @router.post("/incidents/{incident_id}/close")
    async def close(incident_id: str, request: Request) -> JSONResponse:
        return await _change(request, incident_id, "close")

    @router.get("/notifications")
    async def notifications(request: Request) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        bot = getattr(request.app.state, "irc_bot", None)
        try:
            port = int(os.getenv("FM_GW_PORT", "8766"))
        except ValueError:
            port = 8766
        state = bot.status() if bot is not None else {"connected": False, "pending": 0}
        mailer = getattr(request.app.state, "mailer", None)
        email = (mailer.status() if mailer is not None else
                 {"configured": False, "problem": "", "recipients": 0, "pending": 0,
                  "last_sent": "", "last_error": ""})
        return _ok({
            "email": email,
            "irc": {"configured": irc_configured, **state},
            "chat_gateway": {"port": port, "listening": await _gateway_listening(port)},
        })

    @router.post("/notifications/email/test")
    async def email_test(request: Request) -> JSONResponse:
        session, refused = _refuse(request, write=True)
        if refused:
            return refused
        mailer = getattr(request.app.state, "mailer", None)
        if mailer is None:
            return _err("not_configured", "e-mail alerts are not available", 409)
        error = await asyncio.to_thread(mailer.send_test)
        log.info("AUDIT email_test by=%s result=%s", session.get("user_id"), error or "sent")
        await audit.record(request, session, "email_test", result=error or "sent")
        return _ok({"sent": not error, "error": error})

    @router.get("/auditlog")
    async def audit_log(request: Request, limit: int = 100) -> JSONResponse:
        _, refused = _refuse(request, write=False)
        if refused:
            return refused
        trail = getattr(request.app.state, "audit", None)
        if trail is None:
            return _err("not_implemented", "no audit log", 404)
        try:
            view = await asyncio.to_thread(trail.view, max(1, min(limit, HISTORY_MAX)))
        except Exception as exc:  # noqa: BLE001
            return _store_failed(exc)
        return _ok(view)

    return router
