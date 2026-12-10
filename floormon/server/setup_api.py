"""What is set up and what is still missing: the Setup Wizard page.

    GET /api/v1/setup

Signed-in IT users on this machine.  Read only: each step is looked up in the
running system and names the page where it is done.  A step that cannot be
looked up is shown as unknown, never as done.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from floormon.ai import service as ai
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok
from floormon.server.monitor_api import IT_ROLES, device_rows
from floormon.work import rules

log = logging.getLogger(__name__)


def steps(state: Any, *, accounts: Any, store: Any, floor_data: dict, user_floors: Any,
          role: str) -> list[dict]:
    """[{id, view, needed, done}] with done True, False or None (cannot tell)."""
    def users() -> list[dict]:
        return [u for u in accounts.repo.list_users() if u["status"] == "active"]

    def own_devices() -> list[dict]:
        return [d for d in device_rows(floor_data, user_floors, store) if d["source"] == "user"]

    def told() -> bool:
        mailer = getattr(state, "mailer", None)
        return getattr(state, "irc_bot", None) is not None or bool(
            mailer is not None and mailer.status()["configured"])

    def database() -> bool:
        return bool(state.work.repo.ready() and state.work.repo.ready_more()
                    and state.work.triage.ready() and state.remote.ready())

    def staff_door() -> bool:
        door = getattr(state, "lan", None)
        return bool(door is not None and door.state()["running"])

    wanted: list[tuple[str, str, bool, Callable[[], bool]]] = [
        # id, page, needed for daily use, how to look
        ("database", "", True, database),
        ("floor", "v-flr", True, lambda: bool(own_devices())),
        ("monitoring", "v-dev", True, lambda: any(d["status"] != "UNKNOWN" for d in own_devices())),
        ("staff", "v-users", True, lambda: any(u["role"] == "dept_member" for u in users())),
        ("staff_door", "v-server", True, staff_door),
        ("alerts", "v-alr", True, told),
        ("watch", "v-bkp", True, lambda: bool(state.watch.listed()["items"])),
        ("second_approver", "v-users", False,
         lambda: sum(u["role"] in rules.APPROVER_ROLES for u in users()) >= 2),
        ("ai", "v-llm", False, lambda: bool(ai.active_state(role)["available"])),
        ("knowledge", "v-kb", False,
         lambda: any(g["status"] == "reviewed" for g in state.knowledge.listed()["guides"])),
        ("ranges", "v-ipplan", False, lambda: bool(state.assets.view()["plan"]["ranges"])),
        ("computers", "v-pc", False,
         lambda: any(c["enrolled"] for c in state.remote.computers())),
        ("digest", "v-sum", False, lambda: bool(state.insight.settings()["digest_on"])),
    ]
    found = []
    for step, view, needed, look in wanted:
        try:
            done: bool | None = bool(look())
        except Exception as exc:  # noqa: BLE001 - e.g. not available in this setup
            log.debug("setup: cannot tell %s: %s", step, type(exc).__name__)
            done = None
        found.append({"id": step, "view": view, "needed": needed, "done": done})
    return found


def create_router(*, accounts: Any, store: Any, floor_data: dict, user_floors: Any,
                  verifier: Any) -> APIRouter:
    router = APIRouter(prefix="/api/v1/setup")

    @router.get("")
    async def look(request: Request) -> JSONResponse:
        if not _is_direct_local_browser(request):
            return _err("local_only", "only available on this machine", 403)
        session = verifier.verify(request)
        if session is None or session.get("role") not in IT_ROLES:
            return _err("forbidden", "IT sign-in required", 403)
        found = await asyncio.to_thread(
            steps, request.app.state, accounts=accounts, store=store, floor_data=floor_data,
            user_floors=user_floors, role=str(session.get("role")))
        return _ok({"steps": found})

    return router
