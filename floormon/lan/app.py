"""The only thing the local network can reach: staff sign-in, their own tickets, and
what IT chose to tell them.

    GET  /  /join                    the page (an invitation token is in the #fragment)
    POST /api/invite/check           {token}
    POST /api/invite/accept          {token, password}
    POST /api/login  /api/logout     {username, password}
    GET  /api/me                     POST /api/password {current, new}
    GET  /api/tickets                POST /api/tickets {title, place?, detail?, urgent?}
    GET  /api/tickets/{id}/files     POST the file itself (octet-stream, name in X-File-Name):
                                     one's own open ticket, when IT switched "files" on
    GET  /api/tickets/{id}/files/{file}   a copy IT gave back (restored or rescued), as a download
    GET  /api/news                   what IT announces now
    POST /api/ask {text}             before reporting: is it known, urgent, or covered by a guide
    GET  /api/guides                 the advice of guides IT reviewed

Department members only: to the staff routes the owner and IT accounts do not
exist.  IT staff have their own field page when IT turns it on (floormon.lan.tech).
Everything else is 404.  Its sign-in attempts are counted apart from the
main server's, so guessing here cannot lock anyone out there.
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
import re
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, unquote, urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from floormon.accounts.service import AccountError, AccountService
from floormon.chat import router as chat_router
from floormon.lan import agent_api
from floormon.lan import tech as tech_api
from floormon.lan.net import is_lan_or_local
from floormon.lan.parts import PARTS, chosen
from floormon.server.api_v1 import _err, _ok
from floormon.work import notices
from floormon.work.rules import WorkError

log = logging.getLogger(__name__)

COOKIE = "__Host-fm_staff"
MEMBER = "dept_member"
BODY_MAX = 16 * 1024
RESULT_MAX = 64 * 1024              # an agent's report: 8,000 characters, escaped
BODY_SEC = 15.0                     # to send a whole request body
FILE_MAX = 10 * 1024 * 1024         # an attached file; the route, not the gate, reads it
FILE_SEC = 90.0                     # to send one
_UPLOAD = re.compile(r"^/api/tickets/[0-9]{1,9}/files$")
WEB = Path(__file__).parent / "web"
PAGES = {"/": "staff.html", "/join": "staff.html", "/staff.js": "staff.js", "/staff.css": "staff.css",
         "/tech": "tech.html", "/tech.js": "tech.js", "/loc.js": "loc.js"}
_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
          ".css": "text/css; charset=utf-8"}
_FORWARDED = ("x-forwarded-for", "forwarded", "x-real-ip", "cf-connecting-ip", "cf-ray",
              "x-cheng-proxy")
# Sign-in and invitation attempts, per window.
WINDOW_SEC = 300.0
PER_ADDRESS = 20
ALL_ADDRESSES = 200
ADDRESSES_MAX = 1000
GUARDED = ("/api/login", "/api/invite/check", "/api/invite/accept", "/api/password",
           "/agent/enroll", "/api/tech/login", "/api/loc")

SECURITY_HEADERS = (
    (b"content-security-policy", b"default-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
                                 b"form-action 'self'"),
    (b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer"),
    (b"x-frame-options", b"DENY"), (b"cache-control", b"no-store"),
    (b"strict-transport-security", b"max-age=31536000"),
)


class MemberOnly:
    """The account storage as this door sees it: department members and nobody else."""

    def __init__(self, repo: Any) -> None:
        self._repo = repo

    def get_user(self, username: str) -> dict | None:
        user = self._repo.get_user(username)
        return user if user and user["role"] == MEMBER else None

    def get_session(self, token_hash: str) -> dict | None:
        session = self._repo.get_session(token_hash)
        # Someone else's session is unknown here, and is left as it is.
        return session if session and self.get_user(session["username"]) else None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._repo, name)


class Attempts:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._seen: dict[str, list[float]] = {}
        self._all: list[float] = []

    def allow(self, address: str) -> bool:
        now = self._clock()
        with self._lock:
            self._all = [t for t in self._all if now - t < WINDOW_SEC]
            recent = [t for t in self._seen.pop(address, []) if now - t < WINDOW_SEC]
            ok = len(recent) < PER_ADDRESS and len(self._all) < ALL_ADDRESSES
            if ok:
                recent.append(now)
                self._all.append(now)
            self._seen[address] = recent
            while len(self._seen) > ADDRESSES_MAX:
                self._seen.pop(next(iter(self._seen)))
            return ok


class Gate:
    """Checks made before anything else sees a request."""

    def __init__(self, app: Any, base_url: str, attempts: Attempts) -> None:
        self.app = app
        self._host = urlsplit(base_url).netloc.lower()
        self._origin = base_url.rstrip("/").lower()
        self._attempts = attempts

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return await send({"type": "websocket.close", "code": 1008})

        async def guarded(message: dict) -> None:
            if message["type"] == "http.response.start":
                keep = [h for h in message.get("headers", [])
                        if h[0].lower() not in {k for k, _ in SECURITY_HEADERS}]
                message = {**message, "headers": [*keep, *SECURITY_HEADERS]}
            await send(message)

        refused, replay = await self._check(scope, receive)
        if refused is not None:
            return await refused(scope, receive, guarded)
        await self.app(scope, replay, guarded)

    async def _check(self, scope: dict, receive: Any):
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        peer = (scope.get("client") or ("",))[0]
        if not is_lan_or_local(peer) or any(h in headers for h in _FORWARDED):
            return _err("forbidden", "local network only", 403), receive
        if headers.get("host", "").lower() != self._host:       # no other name leads here
            return _err("forbidden", "wrong address", 403), receive
        # Routes match with "$", which forgives a trailing newline; the lists below do not.
        if any(ord(c) < 32 or ord(c) == 127 for c in scope["path"]):
            return _err("bad_request", "wrong address", 400), receive
        method = scope["method"]
        agent = scope["path"].startswith("/agent/")         # programs, never web pages
        if method == "GET" and not agent:
            return None, receive
        if method != "POST":
            return _err("method_not_allowed", "not allowed", 405), receive
        if agent:
            if "origin" in headers or "cookie" in headers:
                return _err("forbidden", "agents only", 403), receive
        elif headers.get("origin", "").lower() != self._origin:
            return _err("forbidden", "Origin not allowed", 403), receive
        if _UPLOAD.match(scope["path"]):
            # Not read here: the route finds out who it is first, then reads at most FILE_MAX.
            length = headers.get("content-length", "")
            if headers.get("content-type", "").split(";")[0].strip().lower() != "application/octet-stream":
                return _err("bad_request", "send the file itself", 400), receive
            if "cookie" not in headers:
                return _err("unauthorized", "sign in first", 401), receive
            if not length.isdigit():
                return _err("length_required", "say how large", 411), receive
            if int(length) > FILE_MAX:
                return _err("too_large", "too large", 413), receive
            if not self._attempts.allow(peer):
                return _err("too_many_attempts", "wait and try again", 429), receive
            return None, receive
        limit = RESULT_MAX if scope["path"] == "/agent/result" else BODY_MAX
        if headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return _err("bad_request", "JSON only", 400), receive
        if scope["path"] in GUARDED and not self._attempts.allow(peer):
            return _err("too_many_attempts", "wait and try again", 429), receive
        body = bytearray()
        deadline = asyncio.get_running_loop().time() + BODY_SEC
        while True:
            try:
                message = await asyncio.wait_for(
                    receive(), max(0.0, deadline - asyncio.get_running_loop().time()))
            except asyncio.TimeoutError:
                return _err("bad_request", "too slow", 408), receive
            if message["type"] != "http.request":
                return _err("bad_request", "incomplete", 400), receive
            body.extend(message.get("body", b""))
            if len(body) > limit:
                return _err("too_large", "too large", 413), receive
            if not message.get("more_body"):
                break
        sent = False

        async def replay() -> dict:
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        return None, replay


def create_lan_app(
    *,
    repo: Any,
    work: Any,
    base_url: str,
    audit: Any = None,
    state: Any = None,
    remote: Any = None,
    parts: Callable[[], dict] | None = None,
    board: Any = None,
    location: Any = None,
    clock: Callable[[], float] = time.monotonic,
) -> FastAPI:
    """*repo* is the account storage, *work* the WorkService, *state* has the notice channels,
    *remote* the RemoteService the agents on staff computers talk to, *parts* says which
    parts IT lets staff use now (all of them when left out), *board* holds IT's
    announcements."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    accounts = AccountService(MemberOnly(repo))
    from floormon.devices.location.limits import RateLimit
    loc_limit = RateLimit()

    def shown_parts() -> dict:
        return chosen(parts()) if parts is not None else {name: True for name in PARTS}

    def part_off() -> JSONResponse:
        return _err("part_off", "IT has switched this part off", 403)

    async def record(actor: str, action: str, target: str = "", **detail: Any) -> None:
        if audit is not None:
            await asyncio.to_thread(audit.record, actor, action, target, door="lan", **detail)

    async def do(work_: Callable, *args: Any) -> tuple[Any, JSONResponse | None]:
        try:
            return await asyncio.to_thread(work_, *args), None
        except (AccountError, WorkError) as exc:
            return None, _err(exc.code, exc.code, exc.status)
        except Exception as exc:  # noqa: BLE001 - e.g. the database is unreachable
            log.warning("lan: store failed: %s", type(exc).__name__)
            return None, _err("store_error", "the data store cannot be used", 500)

    async def read(request: Request) -> dict:
        try:
            body = json.loads(await request.body())
        except (ValueError, UnicodeDecodeError):
            return {}
        return body if isinstance(body, dict) else {}

    async def member(request: Request, *, ready: bool = True) -> tuple[dict | None, JSONResponse | None]:
        who, bad = await do(accounts.session, request.cookies.get(COOKIE))
        if bad is not None:
            return None, bad
        if who is None:
            return None, _err("unauthorized", "sign in first", 401)
        if ready and who["must_change"]:
            return None, _err("must_change", "set your own password first", 403)
        return who, None

    def signed_in(token: str, user: dict) -> JSONResponse:
        reply = _ok({"name": user["name"], "must_change": user["must_change"],
                     "parts": shown_parts()})
        reply.set_cookie(COOKIE, token, httponly=True, secure=True, samesite="strict", path="/",
                         max_age=12 * 3600)
        return reply

    def _page(file_name: str) -> Callable:
        async def serve() -> FileResponse:
            path = WEB / file_name
            return FileResponse(path, media_type=_TYPES[path.suffix])
        return serve

    for route, file_name in PAGES.items():
        app.add_api_route(route, _page(file_name), methods=["GET"])

    @app.get("/loc/{outlet}")
    async def loc_page(outlet: str) -> Response:
        if location is None:
            return _err("not_found", "not found", 404)
        return FileResponse(WEB / "loc.html", media_type=_TYPES[".html"])

    @app.post("/api/loc")
    async def loc_report(request: Request) -> JSONResponse:
        """No sign-in.  The answer is one of three words and never names a device."""
        if location is None:
            return _err("not_found", "not found", 404)
        body = await read(request)
        peer = (request.client.host if request.client else "") or ""
        outlet = body.get("outlet") if isinstance(body.get("outlet"), str) else ""
        if not loc_limit.allow(peer, outlet[:64]):
            return _err("too_many_attempts", "wait and try again", 429)
        word = await asyncio.to_thread(location.scan, outlet, code=body.get("code", ""), waiting=body.get("waiting") is True)
        return _ok({"result": word})

    @app.get("/health")
    async def health() -> JSONResponse:
        return _ok({"up": True})

    @app.post("/api/invite/check")
    async def invite_check(request: Request) -> JSONResponse:
        body = await read(request)
        found, bad = await do(accounts.invite_info, body.get("token"))
        return bad if bad is not None else _ok(found)

    @app.post("/api/invite/accept")
    async def invite_accept(request: Request) -> JSONResponse:
        body = await read(request)
        name, bad = await do(accounts.accept_invite, body.get("token"), body.get("password"))
        if bad is not None:
            return bad
        await record(name, "invite_accept", name)
        return _ok({"username": name})

    @app.post("/api/login")
    async def login(request: Request) -> JSONResponse:
        body = await read(request)
        done, bad = await do(accounts.login, body.get("username"), body.get("password"),
                             (request.client.host if request.client else "") or "?")
        if bad is not None:
            if bad.status_code == 401:
                # Only real staff names are written down, as on the main server: people
                # type passwords into the name box, and the audit log cannot be erased.
                tried = str(body.get('username') or '').strip().lower()
                known, _ = await do(accounts.repo.get_user, tried[:64])
                await record(tried if known else '(unknown)', 'login_failed')
            return bad
        token, user = done
        await record(user["username"], "login")
        return signed_in(token, user)

    @app.post("/api/logout")
    async def logout(request: Request) -> JSONResponse:
        who, _ = await member(request, ready=False)
        if who is not None:
            await do(accounts.logout, request.cookies.get(COOKIE))
            await record(who["username"], "logout")
        reply = _ok({})
        reply.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
        return reply

    @app.get("/api/me")
    async def me(request: Request) -> JSONResponse:
        who, refused = await member(request, ready=False)
        return refused or _ok({"name": who["name"], "username": who["username"],
                               "must_change": who["must_change"], "parts": shown_parts()})

    @app.post("/api/password")
    async def password(request: Request) -> JSONResponse:
        who, refused = await member(request, ready=False)
        if refused:
            return refused
        body = await read(request)
        token, bad = await do(accounts.change_password, request.cookies.get(COOKIE),
                              body.get("current"), body.get("new"))
        if bad is not None:
            return bad
        await record(who["username"], "password_change")
        return signed_in(token, {**who, "must_change": False})

    @app.get("/api/tickets")
    async def tickets(request: Request) -> JSONResponse:
        who, refused = await member(request)
        if refused:
            return refused
        allowed = shown_parts()
        if not allowed["mine"]:
            return part_off()
        found, bad = await do(work.my_tickets, who["username"])
        if bad is not None:
            return bad
        if not allowed["answers"]:
            found = [{**t, "reply": "", "replied_at": None} for t in found]
        return _ok({"tickets": [{**t, "created_at": t["created_at"].isoformat(),
                                 "closed_at": t["closed_at"].isoformat() if t["closed_at"] else "",
                                 "replied_at": t["replied_at"].isoformat() if t["replied_at"] else ""}
                                for t in found]})

    @app.post("/api/tickets")
    async def report(request: Request) -> JSONResponse:
        who, refused = await member(request)
        if refused:
            return refused
        if not shown_parts()["report"]:
            return part_off()
        body = await read(request)
        ticket, bad = await do(work.report, who["username"], who["name"], body)
        if bad is not None:
            return bad
        await record(who["username"], "ticket_create", str(ticket["ticket_id"]),
                     priority=ticket["priority"], source="self")
        if state is not None:
            notices.send(state, "ticket_reported", {
                "ticket": ticket["ticket_id"], "title": ticket["title"],
                "priority": ticket["priority"], "by": who["username"]})
        return _ok({"ticket_id": ticket["ticket_id"]}, status=201)

    @app.get("/api/tickets/{ticket_id}/files")
    async def my_files(ticket_id: int, request: Request) -> JSONResponse:
        who, refused = await member(request)
        if refused:
            return refused
        if not shown_parts()["files"]:
            return part_off()
        if work.attachments is None:
            return _err("not_available", "files are not kept here", 404)
        found, bad = await do(work.attachments.mine, ticket_id, who["username"])
        return bad or _ok({"files": found})

    @app.get("/api/tickets/{ticket_id}/files/{file_id}")
    async def take_back(ticket_id: int, file_id: str, request: Request):
        """A restored or rescued copy that IT gave back: a download, never shown in the page."""
        who, refused = await member(request)
        if refused:
            return refused
        if not shown_parts()["files"]:
            return part_off()
        if work.attachments is None:
            return _err("not_available", "files are not kept here", 404)
        found, bad = await do(work.attachments.read_shared, ticket_id, file_id, who["username"])
        if bad is not None:
            return bad
        meta, data = found
        await record(who["username"], "file_take", str(ticket_id), size=meta["size"], ext=meta["ext"])
        return Response(data, media_type="application/octet-stream", headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(meta["name"], safe=""),
            "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    @app.post("/api/tickets/{ticket_id}/files")
    async def attach(ticket_id: int, request: Request) -> JSONResponse:
        who, refused = await member(request)             # before a byte of the file is read
        if refused:
            return refused
        if not shown_parts()["files"]:
            return part_off()
        if work.attachments is None:
            return _err("not_available", "files are not kept here", 404)
        name = unquote(request.headers.get("x-file-name", ""))[:600]
        data = bytearray()

        async def take() -> bool:
            async for chunk in request.stream():
                data.extend(chunk)
                if len(data) > FILE_MAX:
                    return False
            return True

        try:
            whole = await asyncio.wait_for(take(), FILE_SEC)
        except asyncio.TimeoutError:
            return _err("bad_request", "too slow", 408)
        if not whole:
            return _err("too_large", "too large", 413)
        made, bad = await do(lambda: work.attachments.add(ticket_id, who["username"], name, bytes(data),
                                                            only_own=True))
        if bad is not None:
            return bad
        await record(who["username"], "file_attach", str(ticket_id), size=made["size"], ext=made["ext"],
                     checked=made["checked"])
        return _ok({"file": {"id": made["id"], "name": made["name"], "size": made["size"]}}, status=201)

    async def told(request: Request, part: str, read_them: Callable[[], list]) -> JSONResponse:
        _, refused = await member(request)
        if refused:
            return refused
        if not shown_parts()[part]:
            return part_off()
        found, bad = await do(read_them)
        return bad if bad is not None else _ok({part: found})

    @app.post("/api/ask")
    async def ask(request: Request) -> JSONResponse:
        _, refused = await member(request)
        if refused:
            return refused
        allowed = shown_parts()
        if not allowed["report"]:
            return part_off()
        body = await read(request)

        def look() -> dict:
            # Only what this person could read on the page anyway.
            known = work.knowledge
            guides = known.for_staff() if known is not None and allowed["guides"] else []
            words = known.staff_keywords() if guides else {}
            news = board.current() if board is not None and allowed["news"] else []
            return chat_router.sort(body.get("text"), news, guides, words)

        found, bad = await do(look)             # the words are looked at, not kept
        return bad if bad is not None else _ok(found)

    @app.get("/api/news")
    async def news(request: Request) -> JSONResponse:
        return await told(request, "news", lambda: board.current() if board is not None else [])

    @app.get("/api/guides")
    async def guides(request: Request) -> JSONResponse:
        known = work.knowledge
        return await told(request, "guides", lambda: known.for_staff() if known is not None else [])

    tech_api.add_routes(app, repo=repo, work=work, shown_parts=shown_parts, read=read, do=do, ok=_ok,
                        error=_err, record=record, state=state)

    if remote is not None:
        agent_api.add_routes(app, remote=remote, read=read, ok=_ok, error=_err, record=record,
                             state=state)

    app.add_middleware(Gate, base_url=base_url, attempts=Attempts(clock))
    return app
