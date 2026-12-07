"""Sign-in routes, the cookie verifier and the gate in front of everything else.

    GET  /api/v1/auth/mode            {"mode": "demo" | "password", "google": bool}
    GET  /auth/google/start           to Google (when a client file exists)
    GET  /auth/google/callback        back from Google; sets the cookie
    POST /api/v1/auth/login           {username, password}; sets the cookie
    POST /api/v1/auth/logout
    GET  /api/v1/auth/me
    POST /api/v1/auth/password        {current, new}
    GET  /api/v1/users                owner / it_admin
    POST /api/v1/users                {username, name, role, dept, password}
    PATCH /api/v1/users/{username}    {name?, role?, dept?, status?}
    POST /api/v1/users/{username}/password   {password}  (temporary)
    GET  /api/v1/departments          IT roles

With password sign-in on, every other HTTP path needs a signed-in IT user unless
listed in PUBLIC or ANY_USER below.  Sign-in is only possible from a browser on
this machine: there is no HTTPS yet.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Callable, Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.requests import HTTPConnection

from floormon.accounts.google import GoogleError, GoogleLogin
from floormon.accounts.service import (ADMIN_ROLES, DEPARTMENTS, IT_ROLES, ROLES,
                                       AccountError, AccountService)
from floormon.origin import is_origin_allowed
from floormon.server import audit
from floormon.server.api_v1 import _err, _is_direct_local_browser, _ok, _read_object

log = logging.getLogger(__name__)

COOKIE = "fm_session"
STATE_COOKIE = "fm_google_state"
GOOGLE_PATH = "/auth/google"
LOGIN_PAGE = "/viewer/login.html"
APP_PAGE = "/viewer/app.html"

# Needs no sign-in.  /ingest/events checks its own signature; /auth/callback its own state.
PUBLIC = frozenset({
    "/health", "/favicon.ico", "/api/v1/ai/status", "/ingest/events", "/auth/callback",
    "/auth/google/start", "/auth/google/callback",
    "/api/v1/auth/mode", "/api/v1/auth/login", "/api/v1/auth/logout",
    "/api/v1/auth/me", "/api/v1/auth/password",
    "/api/v1/setup/state", "/api/v1/setup/claim",       # first run only; this computer only; refuse once an owner exists
})
PUBLIC_PREFIXES = ("/viewer/", "/d/")           # /d/<device_id> only redirects to the viewer (a scanned QR); it holds no data
# Any signed-in user.
ANY_USER = frozenset({"/api/v1/teamchat", "/api/v1/my/tickets"})   # each checks the role itself

_MESSAGES = {
    "invalid_login": "wrong user name or password",
    "too_many_attempts": "too many attempts; wait and try again",
    "unauthorized": "sign in first",
    "forbidden": "your role may not do this",
}


def _refusal(code: str, status: int) -> JSONResponse:
    return _err(code, _MESSAGES.get(code, code), status)


class CookieVerifier:
    """SessionVerifier (AF §5.9) over the account service.

    A user who still has to change a temporary password counts as not signed in.
    """

    def __init__(self, accounts: AccountService) -> None:
        self._accounts = accounts

    def lookup(self, connection: Any) -> dict | None:
        """As verify(), but raises when the storage cannot be read."""
        who = self._accounts.session(connection.cookies.get(COOKIE))
        if who is None or who["must_change"]:
            return None
        return {"user_id": who["username"], "name": who["name"], "role": who["role"],
                "dept": who["dept"], "session_id": who["session_id"], "since": who["since"]}

    def verify(self, request: Any) -> dict | None:
        try:
            return self.lookup(request)
        except Exception as exc:  # noqa: BLE001 - no storage means nobody is signed in
            log.error("auth: cannot check a session: %s: %s", type(exc).__name__, exc)
            return None


class AuthGate:
    """ASGI middleware: refuse HTTP requests without the right sign-in.

    WebSockets are checked by their own endpoint.
    """

    def __init__(self, app: Any, verifier: CookieVerifier) -> None:
        self.app = app
        self._verifier = verifier

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            path = scope["path"]
            if not (path in PUBLIC or path == "/viewer" or path.startswith(PUBLIC_PREFIXES)):
                refused = None
                try:
                    who = await asyncio.to_thread(self._verifier.lookup, HTTPConnection(scope))
                    if who is None:
                        refused = _refusal("unauthorized", 401)
                    elif path not in ANY_USER and who["role"] not in IT_ROLES:
                        refused = _refusal("forbidden", 403)
                except Exception as exc:  # noqa: BLE001
                    log.error("auth: cannot check a session: %s: %s", type(exc).__name__, exc)
                    refused = _err("store_error", "the data store cannot be read", 500)
                if refused is not None:
                    await refused(scope, receive, send)
                    return
        await self.app(scope, receive, send)


def mode_router(mode: str, accounts: Any = None, google: GoogleLogin | None = None) -> APIRouter:
    router = APIRouter(prefix="/api/v1/auth")

    def _google_on() -> bool:
        try:
            return bool(google and accounts and google.available() and accounts.repo.google_ready)
        except Exception as exc:  # noqa: BLE001 - database down
            log.warning("auth: cannot check Google sign-in: %s", type(exc).__name__)
            return False

    @router.get("/mode")
    async def auth_mode() -> JSONResponse:
        data: dict = {"mode": mode}
        if mode == "password":
            data["google"] = await asyncio.to_thread(_google_on)
        return _ok(data)

    return router


def google_router(
    accounts: AccountService,
    google: GoogleLogin,
    *,
    public_base_url: str,
    secure_cookie: bool = False,
) -> APIRouter:
    router = APIRouter(prefix=GOOGLE_PATH)
    base = public_base_url.rstrip("/")
    redirect_uri = f"{base}{GOOGLE_PATH}/callback"
    host = base.split("://", 1)[-1].split("/", 1)[0].lower()

    def _back(code: str) -> RedirectResponse:
        response = RedirectResponse(f"{LOGIN_PAGE}?error={code}", status_code=303)
        response.delete_cookie(STATE_COOKIE, path=GOOGLE_PATH)
        return response

    @router.get("/start")
    async def start(request: Request) -> Any:
        if not _is_direct_local_browser(request):
            return _err("local_only", "only available on this machine", 403)
        # The state cookie must be set on the host Google will send the browser back to.
        if request.headers.get("host", "").lower() != host:
            return RedirectResponse(f"{base}{GOOGLE_PATH}/start", status_code=303)
        try:
            if not await asyncio.to_thread(lambda: accounts.repo.google_ready):
                return _back("google_off")
            state, url = google.begin(redirect_uri)
        except GoogleError as exc:
            return _back(exc.code)
        except Exception as exc:  # noqa: BLE001
            log.error("auth: google start: %s: %s", type(exc).__name__, exc)
            return _back("store_error")
        response = RedirectResponse(url, status_code=303)
        # Lax: the cookie must come along when Google navigates the browser back.
        response.set_cookie(STATE_COOKIE, state, httponly=True, samesite="lax",
                            secure=secure_cookie, path=GOOGLE_PATH, max_age=600)
        return response

    @router.get("/callback")
    async def callback(request: Request, state: str = "", code: str = "", error: str = "") -> Any:
        if not _is_direct_local_browser(request):
            return _err("local_only", "only available on this machine", 403)
        if error:
            return _back("google_cancelled")
        try:
            claims = await asyncio.to_thread(
                google.finish, state, request.cookies.get(STATE_COOKIE, ""), code)
            token, user = await asyncio.to_thread(accounts.login_google, claims)
        except (GoogleError, AccountError) as exc:
            if isinstance(exc, AccountError):
                await audit.record(request, {"user_id": "(unknown)"}, "login_google_failed",
                                   reason=exc.code)
            return _back(exc.code)
        except Exception as exc:  # noqa: BLE001
            log.error("auth: google callback: %s: %s", type(exc).__name__, exc)
            return _back("store_error")
        await audit.record(request, {"user_id": user["username"]}, "login_google")
        response = RedirectResponse(APP_PAGE, status_code=303)
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict",
                            secure=secure_cookie, path="/")
        response.delete_cookie(STATE_COOKIE, path=GOOGLE_PATH)
        return response

    return router


def create_router(
    accounts: AccountService,
    *,
    allowed_origins: frozenset[str],
    secure_cookie: bool = False,
    lan_url: "str | Callable[[], str]" = "",
) -> APIRouter:
    router = APIRouter(prefix="/api/v1")

    def _door() -> str:
        """Where staff go now: it can be switched on and off while we run."""
        return lan_url() if callable(lan_url) else lan_url

    def _local(request: Request, *, write: bool) -> JSONResponse | None:
        if not _is_direct_local_browser(request):
            return _err("local_only", "only available on this machine", 403)
        if write and not is_origin_allowed(request.headers.get("origin"), allowed_origins):
            return _err("forbidden", "Origin not allowed for write routes", 403)
        return None

    async def _call(function: Any, *args: Any, **kwargs: Any) -> tuple[Any, JSONResponse | None]:
        """Run a service call off the event loop (hashing is slow on purpose)."""
        try:
            return await asyncio.to_thread(function, *args, **kwargs), None
        except AccountError as exc:
            return None, _refusal(exc.code, exc.status)
        except Exception as exc:  # noqa: BLE001 - e.g. database down; no details outside
            log.error("auth: %s: %s", type(exc).__name__, exc)
            return None, _err("store_error", "the data store cannot be used", 500)

    def _with_cookie(response: JSONResponse, token: str) -> JSONResponse:
        # No Max-Age: the cookie goes when the browser closes; the server also expires it.
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict",
                            secure=secure_cookie, path="/")
        return response

    def _me(who: dict) -> dict:
        return {k: who[k] for k in ("username", "name", "role", "dept", "must_change", "since")}

    # ── signing in and out ──────────────────────────────────────────────────

    @router.post("/auth/login")
    async def login(request: Request) -> JSONResponse:
        refused = _local(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        name = str(body.get("username", "")).strip().lower()[:64]
        try:
            token, user = await asyncio.to_thread(accounts.login, name, body.get("password"))
        except AccountError as exc:
            if exc.status == 401:
                # Only real user names are written down: people type passwords into
                # the name box, and the audit log cannot be erased.
                known, _ = await _call(accounts.repo.get_user, name)
                await audit.record(request, {"user_id": name if known else "(unknown)"},
                                   "login_failed")
            return _refusal(exc.code, exc.status)
        except Exception as exc:  # noqa: BLE001
            log.error("auth: login: %s: %s", type(exc).__name__, exc)
            return _err("store_error", "the data store cannot be used", 500)
        await _call(accounts.logout, request.cookies.get(COOKIE))    # an earlier session ends
        await audit.record(request, {"user_id": user["username"]}, "login")
        who, failed = await _call(accounts.session, token)
        if failed or who is None:
            return failed or _refusal("unauthorized", 401)
        return _with_cookie(_ok(_me(who)), token)

    @router.post("/auth/logout")
    async def logout(request: Request) -> JSONResponse:
        refused = _local(request, write=True)
        if refused:
            return refused
        token = request.cookies.get(COOKIE)
        who, failed = await _call(accounts.session, token)
        if failed:
            return failed
        _, failed = await _call(accounts.logout, token)
        if failed:
            return failed
        if who:
            await audit.record(request, {"user_id": who["username"]}, "logout")
        response = _ok({"signed_out": True})
        response.delete_cookie(COOKIE, path="/")
        return response

    @router.get("/auth/me")
    async def me(request: Request) -> JSONResponse:
        refused = _local(request, write=False)
        if refused:
            return refused
        who, failed = await _call(accounts.session, request.cookies.get(COOKIE))
        if failed:
            return failed
        if who is None:
            return _refusal("unauthorized", 401)
        return _ok({**_me(who), "session_id": who["session_id"]})

    @router.post("/auth/password")
    async def password(request: Request) -> JSONResponse:
        refused = _local(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        token = request.cookies.get(COOKIE)
        new_token, failed = await _call(accounts.change_password, token,
                                        body.get("current"), body.get("new"))
        if failed:
            return failed
        who, failed = await _call(accounts.session, new_token)
        if failed:
            return failed
        await audit.record(request, {"user_id": who["username"]}, "password_change")
        return _with_cookie(_ok(_me(who)), new_token)

    # ── managing users ──────────────────────────────────────────────────────

    async def _admin(request: Request, *, write: bool) -> tuple[dict | None, JSONResponse | None]:
        refused = _local(request, write=write)
        if refused:
            return None, refused
        who, failed = await _call(accounts.session, request.cookies.get(COOKIE))
        if failed:
            return None, failed
        if who is None or who["must_change"]:
            return None, _refusal("unauthorized", 401)
        if who["role"] not in ADMIN_ROLES:
            return None, _refusal("forbidden", 403)
        return who, None

    @router.get("/users")
    async def users(request: Request) -> JSONResponse:
        who, refused = await _admin(request, write=False)
        if refused:
            return refused
        found, failed = await _call(accounts.list_users)
        if failed:
            return failed
        google, failed = await _call(lambda: accounts.repo.google_ready)
        if failed:
            return failed
        return _ok({"users": found, "google": google, "lan": bool(_door()),
                    "roles": list(ROLES), "departments": list(DEPARTMENTS),
                    "me": {"username": who["username"], "role": who["role"]}})

    @router.post("/users")
    async def create(request: Request) -> JSONResponse:
        who, refused = await _admin(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        user, failed = await _call(
            accounts.create_user, who, **{k: body.get(k) for k in
                                          ("username", "name", "role", "dept", "password",
                                           "email")})
        if failed:
            return failed
        await audit.record(request, {"user_id": who["username"]}, "user_create",
                           user["username"], role=user["role"], dept=user["dept"])
        return _ok({"user": user}, status=201)

    @router.patch("/users/{username}")
    async def change(username: str, request: Request) -> JSONResponse:
        who, refused = await _admin(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        result, failed = await _call(accounts.update_user, who, username, body)
        if failed:
            return failed
        user, changed = result
        if changed:
            detail = {k: v or "" for k, v in changed.items()}
            if "email" in detail:                 # addresses stay out of the permanent log
                detail["email"] = "set" if detail["email"] else "removed"
            await audit.record(request, {"user_id": who["username"]}, "user_update", username,
                               **detail)
        return _ok({"user": user})

    @router.post("/users/{username}/password")
    async def reset(username: str, request: Request) -> JSONResponse:
        who, refused = await _admin(request, write=True)
        if refused:
            return refused
        body, bad = await _read_object(request)
        if bad:
            return bad
        _, failed = await _call(accounts.reset_password, who, username, body.get("password"))
        if failed:
            return failed
        await audit.record(request, {"user_id": who["username"]}, "user_reset_password", username)
        return _ok({"reset": True})

    @router.post("/users/{username}/invite")
    async def invite(username: str, request: Request) -> JSONResponse:
        who, refused = await _admin(request, write=True)
        if refused:
            return refused
        door = _door()
        if not door:
            return _err("lan_off", "access from the local network is not switched on", 409)
        made, failed = await _call(accounts.create_invite, who, username)
        if failed:
            return failed
        token, expires = made
        await audit.record(request, {"user_id": who["username"]}, "user_invite", username)
        # The token travels in the #fragment: browsers never send it to a server log.
        return _ok({"url": f"{door.rstrip('/')}/join#{token}",
                    "expires_at": expires.isoformat()}, status=201)

    @router.get("/departments")
    async def departments(request: Request) -> JSONResponse:
        refused = _local(request, write=False)
        if refused:
            return refused
        found, failed = await _call(accounts.list_users)
        if failed:
            return failed
        return _ok({"departments": [
            {"code": code,
             "members": sum(u["dept"] == code and u["status"] == "active" for u in found)}
            for code in DEPARTMENTS]})

    return router
