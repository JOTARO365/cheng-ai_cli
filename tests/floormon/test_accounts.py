"""
tests/floormon/test_accounts.py
-------------------------------
Password sign-in (T-42): hashing, users and roles, sessions, lock-out, the HTTP
and WebSocket gate, the chat gateway's verifier, and the command line.
In memory; see test_store.py for the PostgreSQL storage.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_accounts.py -q
"""
from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from floormon.accounts import passwords, service as service_module
from floormon.accounts.cli import run as cli_run
from floormon.accounts.repo import DuplicateUser, MemoryRepo
from floormon.accounts.service import AccountError, AccountService
from floormon.irc.gateway import Gateway, ServerSessionVerifier
from floormon.irc.session import SessionUser
from floormon.server import auth
from floormon.server.app import create_app
from floormon.server.run import _LabStore

ORIGIN = "http://127.0.0.1:8765"
WS_URL = "ws://127.0.0.1:8765/ws"          # the cookie goes to this host only
# Throwaway values for this test run only.
OWNER_PW = "owner-test-pass-71"
ADMIN_PW = "admin-test-pass-38"
STAFF_PW = "staff-test-pass-54"
MEMBER_PW = "member-test-pass-92"
NEW_PW = "another-test-pass-16"


@pytest.fixture(autouse=True)
def _no_real_google_client(monkeypatch, tmp_path):
    """The owner's own Google client file must not change what these tests see."""
    monkeypatch.setenv("FM_GOOGLE_CLIENT_FILE", str(tmp_path / "no-google.json"))


@pytest.fixture(autouse=True)
def _restore_global_verifier():
    saved = auth._CURRENT_VERIFIER
    yield
    auth.inject_verifier(saved)


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
        self.mono = 1000.0

    def advance(self, **delta) -> None:
        step = timedelta(**delta)
        self.now += step
        self.mono += step.total_seconds()


def _service(*, users: bool = True) -> tuple[AccountService, _Clock]:
    clock = _Clock()
    accounts = AccountService(MemoryRepo(), now=lambda: clock.now, monotonic=lambda: clock.mono)
    if users:
        owner = accounts.create_first_owner("boss", "Boss", OWNER_PW)
        for name, role, dept, password in (("ada", "it_admin", "it", ADMIN_PW),
                                           ("sam", "it_staff", "it", STAFF_PW),
                                           ("mint", "dept_member", "sales", MEMBER_PW)):
            accounts.create_user(owner, username=name, name=name.title(), role=role,
                                 dept=dept, password=password)
            accounts.repo.update_user(name, must_change=False)
    return accounts, clock


def _code(call, *args, **kwargs) -> str:
    with pytest.raises(AccountError) as caught:
        call(*args, **kwargs)
    return caught.value.code


def _actor(accounts, username):
    return accounts.repo.get_user(username)


REAL_P = passwords.SCRYPT_P


@pytest.fixture(autouse=True)
def _quick_hashes(monkeypatch):
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)      # the real setting is slow on purpose


# ── passwords ───────────────────────────────────────────────────────────────

def test_hashes_are_salted_and_verify(monkeypatch):
    monkeypatch.setattr(passwords, "SCRYPT_P", REAL_P)
    first, second = passwords.hash_password(OWNER_PW), passwords.hash_password(OWNER_PW)
    assert first != second and first.startswith("scrypt$16384$8$5$")
    assert OWNER_PW not in first
    assert passwords.verify_password(OWNER_PW, first)
    assert not passwords.verify_password(OWNER_PW + "x", first)


@pytest.mark.parametrize("stored", ["", "plain", "scrypt$1$2$3", "md5$1$1$1$a$b",
                                    "scrypt$x$8$5$AAAA$AAAA", "scrypt$16384$8$5$!!!$AAAA"])
def test_a_damaged_hash_never_matches(stored):
    assert passwords.verify_password("anything", stored) is False


def test_the_same_text_in_another_unicode_form_matches():
    stored = passwords.hash_password("pass-ﬁle-word-9")        # the "fi" ligature
    assert passwords.verify_password("pass-file-word-9", stored)


@pytest.mark.parametrize("password, why", [
    ("short1!", "password_short"), ("x" * 129, "password_long"),
    ("my-somchai-secret", "password_has_username"), ("password123", "password_common"),
    ("aaaaaaaaaaaa", "password_common"), (None, "password_missing"),
    ("ok-length-\ud800-text", "password_missing"), ("รหัสผ่านภาษาไทยยาวพอ", ""),
])
def test_password_rules(password, why):
    assert passwords.problem(password, "somchai") == why


# ── signing in ──────────────────────────────────────────────────────────────

def test_login_gives_a_session_and_stores_no_secret():
    accounts, _ = _service()
    token, user = accounts.login(" BOSS ", OWNER_PW)
    assert user["role"] == "owner" and "password_hash" not in user
    assert accounts.session(token)["username"] == "boss"
    stored = json.dumps(accounts.repo._sessions, default=str)
    assert token not in stored
    assert accounts.session(token + "x") is None
    assert accounts.session(None) is None and accounts.session("x" * 500) is None


@pytest.mark.parametrize("username, password", [
    ("boss", "wrong-password-1"), ("nobody", OWNER_PW), ("", ""), ("boss", None),
    ("boss", "x" * 500), ("../etc", OWNER_PW),
])
def test_every_refusal_looks_the_same(username, password):
    accounts, _ = _service()
    assert _code(accounts.login, username, password) == "invalid_login"


def test_a_disabled_user_cannot_sign_in():
    accounts, _ = _service()
    accounts.update_user(_actor(accounts, "boss"), "sam", {"status": "disabled"})
    assert _code(accounts.login, "sam", STAFF_PW) == "invalid_login"


def test_five_failures_lock_the_name_for_a_while():
    accounts, clock = _service()
    for _ in range(service_module.FAILS_BEFORE_LOCK):
        _code(accounts.login, "boss", "wrong-password-1")
    assert _code(accounts.login, "boss", OWNER_PW) == "too_many_attempts"
    accounts.login("ada", ADMIN_PW)                        # others are not affected
    clock.advance(seconds=service_module.LOCK_SEC + 1)
    accounts.login("boss", OWNER_PW)


def test_unknown_names_lock_the_same_way():
    accounts, _ = _service()
    for _ in range(service_module.FAILS_BEFORE_LOCK):
        assert _code(accounts.login, "ghost", "wrong-password-1") == "invalid_login"
    assert _code(accounts.login, "ghost", "wrong-password-1") == "too_many_attempts"


def test_success_clears_the_failure_count():
    accounts, _ = _service()
    for _ in range(service_module.FAILS_BEFORE_LOCK - 1):
        _code(accounts.login, "boss", "wrong-password-1")
    accounts.login("boss", OWNER_PW)
    for _ in range(service_module.FAILS_BEFORE_LOCK - 1):
        _code(accounts.login, "boss", "wrong-password-1")
    accounts.login("boss", OWNER_PW)


def test_guessing_many_names_is_stopped():
    accounts, clock = _service()
    for i in range(service_module.GLOBAL_FAILS_PER_MINUTE):
        _code(accounts.login, f"guess{i}", "wrong-password-1")
    assert _code(accounts.login, "boss", OWNER_PW) == "too_many_attempts"
    clock.advance(seconds=61)
    accounts.login("boss", OWNER_PW)


@pytest.mark.parametrize("names, most", [
    (["boss"] * 40, service_module.RUNNING_MAX),
    ([f"guess{i}" for i in range(40)], service_module.RUNNING_MAX),
])
def test_many_attempts_at_once_cannot_all_be_checked(monkeypatch, names, most):
    accounts, _ = _service()
    checked, release = [], threading.Event()
    real = passwords.verify_password

    def slow(password, stored):
        checked.append(1)
        release.wait(5)
        return real(password, stored)

    monkeypatch.setattr(passwords, "verify_password", slow)
    codes = []
    threads = [threading.Thread(
        target=lambda n=n: codes.append(_code(accounts.login, n, "wrong-password-1")))
        for n in names]
    for t in threads:
        t.start()
    for _ in range(200):
        if len(codes) == len(names) - most:
            break
        time.sleep(0.01)
    release.set()
    for t in threads:
        t.join()
    assert len(checked) == most
    assert codes.count("too_many_attempts") == len(names) - most
    assert accounts._running == {}


def test_a_failed_storage_call_releases_its_attempt():
    accounts, _ = _service()
    real = accounts.repo.get_user

    def broken(name):
        raise RuntimeError("database gone")

    accounts.repo.get_user = broken
    for _ in range(10):
        with pytest.raises(RuntimeError):
            accounts.login("boss", OWNER_PW)
    accounts.repo.get_user = real
    accounts.login("boss", OWNER_PW)


def test_sessions_end_by_age_and_idleness():
    accounts, clock = _service()
    idle, _ = accounts.login("boss", OWNER_PW)
    clock.advance(hours=1, minutes=59)
    assert accounts.session(idle)
    clock.advance(hours=2)
    assert accounts.session(idle) is None
    busy, _ = accounts.login("boss", OWNER_PW)
    for _ in range(11):
        clock.advance(hours=1)
        assert accounts.session(busy)
    clock.advance(hours=1)
    assert accounts.session(busy) is None


def test_logout_and_the_session_cap():
    accounts, clock = _service()
    tokens = []
    for _ in range(service_module.SESSIONS_PER_USER + 2):
        tokens.append(accounts.login("boss", OWNER_PW)[0])
        clock.advance(seconds=1)
    assert accounts.session(tokens[0]) is None
    assert len(accounts.repo.user_sessions("boss")) == service_module.SESSIONS_PER_USER
    accounts.logout(tokens[-1])
    assert accounts.session(tokens[-1]) is None


def test_changing_the_password_ends_every_other_session():
    accounts, _ = _service()
    here, _ = accounts.login("sam", STAFF_PW)
    elsewhere, _ = accounts.login("sam", STAFF_PW)
    assert _code(accounts.change_password, here, "wrong-password-1", NEW_PW) == "wrong_password"
    assert _code(accounts.change_password, here, STAFF_PW, "short") == "password_short"
    assert _code(accounts.change_password, here, STAFF_PW, STAFF_PW) == "password_unchanged"
    assert _code(accounts.change_password, "bogus", STAFF_PW, NEW_PW) == "unauthorized"
    fresh = accounts.change_password(here, STAFF_PW, NEW_PW)
    assert accounts.session(here) is None and accounts.session(elsewhere) is None
    assert accounts.session(fresh)["must_change"] is False
    assert _code(accounts.login, "sam", STAFF_PW) == "invalid_login"
    accounts.login("sam", NEW_PW)


# ── managing users ──────────────────────────────────────────────────────────

def test_only_one_first_owner():
    accounts, _ = _service()
    assert _code(accounts.create_first_owner, "x-owner", "X", OWNER_PW) == "owner_exists"


@pytest.mark.parametrize("fields, why", [
    ({"username": "A!"}, "bad_username"), ({"username": "ab"}, "bad_username"),
    ({"username": "sam"}, "username_taken"), ({"name": ""}, "bad_name"),
    ({"name": "x" * 65}, "bad_name"), ({"role": "root"}, "bad_role"),
    ({"dept": "space"}, "bad_dept"), ({"role": "dept_member", "dept": ""}, "dept_required"),
    ({"password": "short"}, "password_short"),
])
def test_new_users_are_checked(fields, why):
    accounts, _ = _service()
    values = {"username": "newbie", "name": "New", "role": "it_staff", "dept": "it",
              "password": NEW_PW, **fields}
    assert _code(accounts.create_user, _actor(accounts, "boss"), **values) == why


def test_a_new_user_must_change_the_temporary_password():
    accounts, _ = _service()
    user = accounts.create_user(_actor(accounts, "ada"), username="newbie", name="N\r\nB",
                                role="guest", dept="", password=NEW_PW)
    assert user["must_change"] is True and user["name"] == "N B"


@pytest.mark.parametrize("actor, role, allowed", [
    ("boss", "owner", True), ("boss", "it_admin", True), ("ada", "it_staff", True),
    ("ada", "dept_member", True), ("ada", "it_admin", False), ("ada", "owner", False),
    ("sam", "guest", False), ("mint", "guest", False),
])
def test_who_may_create_which_role(actor, role, allowed):
    accounts, _ = _service()
    call = lambda: accounts.create_user(_actor(accounts, actor), username="newbie", name="N",
                                        role=role, dept="it", password=NEW_PW)
    if allowed:
        assert call()["role"] == role
    else:
        assert _code(call) == "forbidden"


def test_an_admin_cannot_touch_the_upper_roles():
    accounts, _ = _service()
    ada = _actor(accounts, "ada")
    for target in ("boss", "ada"):
        assert _code(accounts.update_user, ada, target, {"name": "x"}) == "forbidden"
    assert _code(accounts.update_user, ada, "sam", {"role": "owner"}) == "forbidden"
    assert _code(accounts.reset_password, ada, "boss", NEW_PW) == "forbidden"


def test_nobody_changes_their_own_role_and_the_last_owner_stays():
    accounts, _ = _service()
    boss = _actor(accounts, "boss")
    assert _code(accounts.update_user, boss, "boss", {"role": "guest"}) == "not_yourself"
    assert _code(accounts.update_user, boss, "boss", {"status": "disabled"}) == "not_yourself"
    assert _code(accounts.reset_password, boss, "boss", NEW_PW) == "not_yourself"
    assert accounts.update_user(boss, "boss", {"name": "Chief"})[0]["name"] == "Chief"
    accounts.update_user(boss, "ada", {"role": "owner"})
    ada = _actor(accounts, "ada")
    accounts.update_user(ada, "boss", {"role": "it_staff"})    # one owner is still left
    stale = dict(boss, role="owner")                           # an out-of-date actor
    assert _code(accounts.update_user, stale, "ada", {"status": "disabled"}) == "last_owner"


@pytest.mark.parametrize("changes", [{"status": "disabled"}, {"role": "guest"}, {"dept": "hr"}])
def test_changing_access_ends_the_sessions(changes):
    accounts, _ = _service()
    token, _ = accounts.login("sam", STAFF_PW)
    accounts.update_user(_actor(accounts, "boss"), "sam", changes)
    assert accounts.session(token) is None


def test_a_name_change_keeps_the_session():
    accounts, _ = _service()
    token, _ = accounts.login("sam", STAFF_PW)
    accounts.update_user(_actor(accounts, "boss"), "sam", {"name": "Samuel"})
    assert accounts.session(token)["name"] == "Samuel"


@pytest.mark.parametrize("changes", [{}, {"password_hash": "x"}, {"username": "z"},
                                     {"status": "deleted"}, {"must_change": False}])
def test_only_listed_fields_change(changes):
    accounts, _ = _service()
    assert _code(accounts.update_user, _actor(accounts, "boss"), "sam", changes) == "bad_request"


def test_reset_password_forces_a_change_and_signs_out():
    accounts, _ = _service()
    token, _ = accounts.login("sam", STAFF_PW)
    for _ in range(service_module.FAILS_BEFORE_LOCK):
        _code(accounts.login, "sam", "wrong-password-1")
    accounts.reset_password(_actor(accounts, "boss"), "sam", NEW_PW)
    assert accounts.session(token) is None
    assert accounts.login("sam", NEW_PW)[1]["must_change"] is True      # lock cleared too
    assert _code(accounts.reset_password, _actor(accounts, "boss"), "ghost", NEW_PW) == "unknown_user"


def test_the_memory_store_refuses_unknown_columns():
    accounts, _ = _service()
    with pytest.raises(ValueError):
        accounts.repo.update_user("sam", created_by="someone")
    with pytest.raises(DuplicateUser):
        accounts.repo.insert_user(accounts.repo.get_user("sam"))


# ── HTTP ────────────────────────────────────────────────────────────────────

def _app(accounts=None, monitoring=True):
    accounts = accounts or _service()[0]
    store = _LabStore()
    app = create_app(store=store, floor_data={}, accounts=accounts, monitoring=monitoring,
                     public_base_url=ORIGIN, allowed_origins=frozenset({ORIGIN}))
    return app, accounts, store


def _client(app, **kwargs) -> TestClient:
    kwargs.setdefault("headers", {"origin": ORIGIN})
    return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000), **kwargs)


def _signed_in(app, username, password) -> TestClient:
    client = _client(app)
    reply = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert reply.status_code == 200, reply.text
    return client


PROTECTED = ["/api/v1/status", "/api/v1/incidents", "/api/v1/devices", "/api/v1/auditlog",
             "/api/v1/notifications", "/api/v1/incidents/history", "/api/v1/users",
             "/api/v1/departments", "/api/v1/teamchat", "/floors/office1.floor.json",
             "/api/v1/floorplans", "/docs", "/openapi.json", "/no-such-path",
             "/api/v1/approvals", "/api/v1/ai/providers", "/api/v1/approval-requests", "/api/v1/hardening/status", "/api/v1/ransom"]


@pytest.mark.parametrize("path", PROTECTED)
def test_everything_needs_a_sign_in(path):
    app, _, _ = _app()
    reply = _client(app).get(path)
    assert reply.status_code == 401, path
    assert reply.json()["error"]["code"] == "unauthorized"
    assert "content-security-policy" in {k.lower() for k in reply.headers}


@pytest.mark.parametrize("path", ["/health", "/api/v1/auth/mode", "/api/v1/ai/status"])
def test_public_paths(path):
    app, _, _ = _app()
    assert _client(app).get(path).status_code == 200


def test_the_mode_is_announced():
    app, _, _ = _app()
    assert _client(app).get("/api/v1/auth/mode").json()["data"] == {"mode": "password",
                                                                  "google": False}
    demo = create_app(floor_data={})
    assert _client(demo).get("/api/v1/auth/mode").json()["data"] == {"mode": "demo"}
    assert _client(demo).post("/api/v1/auth/login", json={}).status_code == 404


def test_login_sets_a_protected_cookie_and_opens_the_pages():
    app, _, store = _app()
    client = _client(app)
    reply = client.post("/api/v1/auth/login", json={"username": "ada", "password": ADMIN_PW})
    cookie = reply.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie
    assert "secure" not in cookie and "max-age" not in cookie
    assert ADMIN_PW not in reply.text and "scrypt" not in reply.text
    assert reply.json()["data"]["role"] == "it_admin"
    for path in ("/api/v1/status", "/api/v1/devices", "/api/v1/users", "/api/v1/teamchat"):
        assert client.get(path).status_code == 200, path
    assert client.get("/api/v1/auth/me").json()["data"]["username"] == "ada"
    assert [e.action for e in store.list_audit()] == ["login"]


def test_logout_ends_the_session_on_the_server():
    app, _, _ = _app()
    client = _signed_in(app, "ada", ADMIN_PW)
    token = client.cookies.get("fm_session")
    assert client.post("/api/v1/auth/logout").status_code == 200
    client.cookies.set("fm_session", token)                  # replaying the old cookie
    assert client.get("/api/v1/status").status_code == 401


@pytest.mark.parametrize("headers", [
    {}, {"origin": "http://evil.example"},
    {"origin": ORIGIN, "x-forwarded-for": "1.2.3.4"},
    {"origin": ORIGIN, "host": "evil.example"},
])
def test_sign_in_only_from_this_machine_and_these_pages(headers):
    app, _, _ = _app()
    reply = _client(app, headers=headers).post(
        "/api/v1/auth/login", json={"username": "ada", "password": ADMIN_PW})
    assert reply.status_code == 403 and "set-cookie" not in reply.headers


def test_failed_logins_are_recorded_without_stray_text():
    app, _, store = _app()
    client = _client(app)
    client.post("/api/v1/auth/login", json={"username": "ada", "password": "wrong-password-1"})
    # a password typed into the name box must not reach the log
    client.post("/api/v1/auth/login", json={"username": "Secret-Typed-Here", "password": "x"})
    rows = store.list_audit()
    assert [(r.action, r.actor) for r in rows] == [("login_failed", "(unknown)"),
                                                   ("login_failed", "ada")]
    assert "secret-typed" not in json.dumps([r.detail for r in rows]).lower()


def test_lockout_over_http():
    app, _, _ = _app()
    client = _client(app)
    for _ in range(service_module.FAILS_BEFORE_LOCK):
        assert client.post("/api/v1/auth/login",
                           json={"username": "ada", "password": "no-1234567"}).status_code == 401
    reply = client.post("/api/v1/auth/login", json={"username": "ada", "password": ADMIN_PW})
    assert reply.status_code == 429


@pytest.mark.parametrize("body", ["", "[]", "{broken", '{"username": 5}'])
def test_odd_login_bodies_are_refused(body):
    app, _, _ = _app()
    reply = _client(app).post("/api/v1/auth/login", content=body,
                              headers={"origin": ORIGIN, "content-type": "application/json"})
    assert reply.status_code in (400, 401)


def test_a_temporary_password_opens_nothing_until_changed():
    app, accounts, _ = _app()
    accounts.reset_password(_actor(accounts, "boss"), "sam", NEW_PW)
    client = _signed_in(app, "sam", NEW_PW)
    assert client.get("/api/v1/auth/me").json()["data"]["must_change"] is True
    assert client.get("/api/v1/status").status_code == 401
    assert client.get("/api/v1/users").status_code == 401
    reply = client.post("/api/v1/auth/password",
                        json={"current": NEW_PW, "new": "yet-another-pass-27"})
    assert reply.status_code == 200 and reply.json()["data"]["must_change"] is False
    assert client.get("/api/v1/status").status_code == 200


def test_a_member_of_another_department_sees_no_network_data():
    app, _, _ = _app()
    client = _signed_in(app, "mint", MEMBER_PW)
    assert client.get("/api/v1/teamchat").status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 200
    for path in ("/api/v1/status", "/api/v1/devices", "/api/v1/users", "/api/v1/auditlog",
                 "/floors/office1.floor.json"):
        assert client.get(path).status_code == 403, path


def test_staff_monitor_but_do_not_manage():
    app, _, store = _app()
    client = _signed_in(app, "sam", STAFF_PW)
    incident = store.open_incident("down", ["sw"])
    assert client.post(f"/api/v1/incidents/{incident}/ack", json={}).status_code == 200
    assert store.list_audit()[0].actor == "sam"
    assert client.get("/api/v1/users").status_code == 403
    assert client.post("/api/v1/users", json={}).status_code == 403
    assert client.post("/api/v1/ai/provider", json={"id": "ollama"}).status_code == 403


def test_owner_may_use_the_admin_routes():
    app, _, _ = _app()
    client = _signed_in(app, "boss", OWNER_PW)
    assert client.get("/api/v1/ai/providers").status_code == 200


def test_user_management_over_http():
    app, _, store = _app()
    boss = _signed_in(app, "boss", OWNER_PW)
    listed = boss.get("/api/v1/users").json()
    assert listed["source"] == "live" and len(listed["data"]["users"]) == 4
    assert "password" not in json.dumps(listed["data"]["users"])
    new = {"username": "nok", "name": "Nok", "role": "it_staff", "dept": "it", "password": NEW_PW}
    assert boss.post("/api/v1/users", json=new).status_code == 201
    assert boss.post("/api/v1/users", json=new).json()["error"]["code"] == "username_taken"
    changed = boss.patch("/api/v1/users/nok", json={"status": "disabled"})
    assert changed.json()["data"]["user"]["status"] == "disabled"
    assert boss.post("/api/v1/users/nok/password", json={"password": NEW_PW}).status_code == 200
    assert boss.patch("/api/v1/users/ghost", json={"name": "x"}).status_code == 404
    counts = {d["code"]: d["members"] for d in
              boss.get("/api/v1/departments").json()["data"]["departments"]}
    assert counts["it"] == 3 and counts["sales"] == 1
    actions = [e.action for e in store.list_audit()]
    assert actions == ["user_reset_password", "user_update", "user_create", "login"]
    assert NEW_PW not in json.dumps([e.detail for e in store.list_audit()])


@pytest.mark.parametrize("headers", [{}, {"origin": "http://evil.example"}])
def test_user_changes_need_an_allowed_origin(headers):
    app, accounts, _ = _app()
    boss = _signed_in(app, "boss", OWNER_PW)
    boss.headers.pop("origin")
    for method, path in (("post", "/api/v1/users"), ("patch", "/api/v1/users/sam"),
                         ("post", "/api/v1/users/sam/password"),
                         ("post", "/api/v1/auth/password"), ("post", "/api/v1/auth/logout")):
        reply = getattr(boss, method)(path, json={}, headers=headers)
        assert reply.status_code == 403, path
    assert accounts.repo.get_user("sam")["status"] == "active"


def test_a_broken_user_store_lets_nobody_in():
    app, accounts, _ = _app()
    client = _signed_in(app, "ada", ADMIN_PW)

    def broken(*args):
        raise RuntimeError("database gone: secret-detail")

    accounts.repo.get_session = broken
    reply = client.get("/api/v1/status")
    assert reply.status_code == 500 and "secret-detail" not in reply.text
    assert client.get("/api/v1/auth/me").status_code == 500


# ── WebSocket ───────────────────────────────────────────────────────────────

def _hello(client) -> dict:
    with client.websocket_connect(WS_URL, headers={"origin": ORIGIN}) as ws:
        ws.send_json({"v": 1, "kind": "hello"})
        return ws.receive_json()


def test_live_status_needs_an_it_session():
    app, _, _ = _app()
    assert _hello(_client(app))["code"] == "unauthorized"
    assert _hello(_signed_in(app, "mint", MEMBER_PW))["code"] == "unauthorized"
    assert _hello(_signed_in(app, "sam", STAFF_PW))["kind"] == "snapshot"


def test_live_status_stops_when_the_user_is_disabled(monkeypatch):
    from floormon.server import app as app_module
    monkeypatch.setattr(app_module, "WS_RECHECK_SEC", 0.05)
    app, accounts, _ = _app()
    client = _signed_in(app, "sam", STAFF_PW)
    with client.websocket_connect(WS_URL, headers={"origin": ORIGIN}) as ws:
        ws.send_json({"v": 1, "kind": "hello"})
        assert ws.receive_json()["kind"] == "snapshot"
        accounts.update_user(_actor(accounts, "boss"), "sam", {"status": "disabled"})
        for _ in range(50):
            message = ws.receive_json()
            if message["kind"] != "ping":
                break
        assert message["code"] == "unauthorized"


# ── chat gateway ────────────────────────────────────────────────────────────

@pytest.fixture
def live_server():
    import uvicorn
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    accounts = _service()[0]
    app = create_app(floor_data={}, accounts=accounts, public_base_url=f"http://127.0.0.1:{port}")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}", accounts
    server.should_exit = True
    thread.join(timeout=5)


def _ws_request(token: str, **headers) -> SimpleNamespace:
    from websockets.datastructures import Headers
    values = {"Host": "127.0.0.1:8766", **headers}
    if token:
        values["Cookie"] = f"other=1; fm_session={token}"
    return SimpleNamespace(headers=Headers(values))


def test_the_gateway_asks_the_server_who_the_cookie_belongs_to(live_server):
    url, accounts = live_server
    verifier = ServerSessionVerifier(url)
    token, _ = accounts.login("mint", MEMBER_PW)
    user = verifier.verify(_ws_request(token))
    assert (user.user_id, user.role, user.dept, user.name) == ("mint", "dept_member", "sales", "Mint")
    assert verifier.verify(_ws_request("")) is None
    assert verifier.verify(_ws_request("A" * 43)) is None
    assert verifier.verify(_ws_request("bad token!" * 4)) is None
    assert verifier.verify(_ws_request(token, **{"X-Forwarded-For": "1.2.3.4"})) is None
    accounts.logout(token)
    assert verifier.verify(_ws_request(token)) is None


def test_the_gateway_refuses_a_temporary_password(live_server):
    url, accounts = live_server
    accounts.reset_password(_actor(accounts, "boss"), "sam", NEW_PW)
    token, _ = accounts.login("sam", NEW_PW)
    assert ServerSessionVerifier(url).verify(_ws_request(token)) is None


def test_no_server_means_nobody_is_signed_in():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    verifier = ServerSessionVerifier(f"http://127.0.0.1:{port}", timeout=0.5)
    assert verifier.verify(_ws_request("A" * 43)) is None


@pytest.mark.parametrize("url", ["http://192.168.1.10:8765", "https://127.0.0.1:8765",
                                 "http://example.com", "http://127.0.0.1.example.com"])
def test_the_cookie_is_only_sent_to_this_machine(url):
    with pytest.raises(ValueError):
        ServerSessionVerifier(url)


def test_an_open_chat_closes_when_the_session_ends():
    class _Verifier:
        user = SessionUser("sam", "it_staff", "it", "s")

        def verify(self, request):
            return self.user

    class _Socket:
        request = None
        closed = None

        async def close(self, code, reason):
            self.closed = (code, reason)

    async def scenario():
        verifier, ws = _Verifier(), _Socket()
        gateway = Gateway(session_verifier=verifier, recheck_sec=0.01)
        task = asyncio.create_task(gateway._watch_session(ws, verifier.user))
        await asyncio.sleep(0.05)
        assert ws.closed is None
        verifier.user = SessionUser("sam", "guest", None, "s")       # role changed
        await asyncio.wait_for(task, 2)
        assert ws.closed == (1008, "session ended")

    asyncio.run(scenario())


@pytest.mark.parametrize("env, message", [
    ({}, "FM_AUTH=password"),
    ({"FM_AUTH": "password", "FM_DEV_STUB_AUTH": "1"}, "cannot run"),
])
def test_gateway_start_rules(monkeypatch, env, message):
    from floormon.irc import gateway
    for key in ("FM_AUTH", "FM_DEV_STUB_AUTH"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(SystemExit, match=message):
        gateway.main()


@pytest.mark.parametrize("env, message", [
    ({"FM_AUTH": "google"}, "FM_AUTH must be"),
    ({"FM_AUTH": "password", "FM_DEV_STUB_AUTH": "1"}, "cannot run"),
    ({"FM_AUTH": "password", "FM_SERVER_HOST": "0.0.0.0"}, "without HTTPS"),
    ({"FM_AUTH": "password"}, "needs FM_STORE=postgres"),
])
def test_server_start_rules(monkeypatch, env, message):
    from floormon.server import run
    for key in ("FM_AUTH", "FM_DEV_STUB_AUTH", "FM_SERVER_HOST", "FM_STORE", "FM_MOCK_API"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(run.uvicorn, "run", lambda *a, **k: pytest.fail("server started"))
    with pytest.raises(SystemExit, match=message):
        run.main()


# ── command line ────────────────────────────────────────────────────────────

def _cli(accounts, argv, answers=(), secrets=()):
    answers, secrets = iter(answers), iter(secrets)
    return cli_run(argv, accounts, read=lambda _: next(answers),
                   read_secret=lambda _: next(secrets))


def test_create_the_owner_from_the_command_line(capsys):
    accounts, _ = _service(users=False)
    code = _cli(accounts, ["create-owner"], ["Chief", "The Chief"],
                ["short", OWNER_PW, "different-pass-1", OWNER_PW, OWNER_PW])
    assert code == 0
    assert accounts.login("chief", OWNER_PW)[1]["must_change"] is False
    assert OWNER_PW not in capsys.readouterr().out
    assert _cli(accounts, ["create-owner"]) == 1


def test_recover_a_password_and_list(capsys):
    accounts, _ = _service()
    accounts.update_user(_actor(accounts, "boss"), "sam", {"status": "disabled"})
    assert _cli(accounts, ["reset-password", "sam"], secrets=[NEW_PW, NEW_PW]) == 0
    accounts.login("sam", NEW_PW)
    assert _cli(accounts, ["reset-password", "ghost"]) == 1
    capsys.readouterr()
    assert _cli(accounts, ["list"]) == 0
    out = capsys.readouterr().out
    assert "boss" in out and "scrypt" not in out


def test_three_bad_passwords_give_up():
    accounts, _ = _service(users=False)
    with pytest.raises(SystemExit):
        _cli(accounts, ["create-owner"], ["chief", "Chief"], ["a", "b", "c"])
    assert accounts.list_users() == []


def test_action_requests_through_the_whole_app():
    """A request is asked by IT staff, approved by an administrator with a fresh sign-in, and a
    department member sees nothing of it."""
    app, accounts, _ = _app()
    staff = _signed_in(app, "sam", STAFF_PW)
    made = staff.post("/api/v1/approval-requests", json={"action": "accounts.unlock", "args": {"account": "mint"},
                                                         "target": "account:mint"})
    assert made.status_code == 201, made.text
    admin = _signed_in(app, "ada", ADMIN_PW)
    [card] = admin.get("/api/v1/approval-requests").json()["data"]["requests"]
    assert card["risk"] == "R2" and card["asked_by"] == "sam" and card["blocked"] == ""
    assert admin.post("/api/v1/approval-requests/step-up", json={"password": "wrong"}).status_code == 401
    assert admin.post("/api/v1/approval-requests/step-up", json={"password": ADMIN_PW}).status_code == 200
    done = admin.post(f"/api/v1/approval-requests/{card['approval_id']}/approve", json={"seen_hash": card["args_hash"]})
    assert done.status_code == 200 and done.json()["data"]["enough"] is True
    assert _signed_in(app, "mint", MEMBER_PW).get("/api/v1/approval-requests").status_code == 403


def test_the_request_form_turns_typed_words_into_one_known_target():
    app, accounts, _ = _app()
    staff = _signed_in(app, "sam", STAFF_PW)
    catalog = staff.get("/api/v1/approval-requests").json()["data"]["actions"]
    assert {a["action"] for a in catalog} >= {"accounts.create", "accounts.unlock"} and all(a["target_arg"] for a in catalog)
    # a display name is turned into the account's user name, and that is what the approver reads
    made = staff.post("/api/v1/approval-requests", json={"action": "accounts.unlock", "args": {"account": "Mint"}})
    assert made.status_code == 201, made.text
    # a new account needs a free name; a taken one, a bad one and an unknown device are refused
    assert staff.post("/api/v1/approval-requests", json={"action": "accounts.create", "args": {
        "account": "NewBie", "role": "dept_member", "dept": "sales"}}).status_code == 201
    taken = staff.post("/api/v1/approval-requests", json={"action": "accounts.create", "args": {
        "account": "mint", "role": "dept_member", "dept": "sales"}})
    assert taken.status_code == 409 and taken.json()["error"]["code"] == "target_already_exists"
    unknown = staff.post("/api/v1/approval-requests", json={"action": "probe.read_status", "args": {"device": "sw-core"}})
    assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "target_unknown_target"
    shown = {c["action"]: {l["label"]: l["value"] for l in c["lines"]}
             for c in staff.get("/api/v1/approval-requests").json()["data"]["requests"]}
    assert shown["accounts.unlock"] == {"account": "mint"} and shown["accounts.create"]["account"] == "newbie"


def test_hardening_status_is_for_administrators_only(monkeypatch):
    monkeypatch.setenv("FM_AI", "off")
    app, accounts, _ = _app()
    admin = _signed_in(app, "ada", ADMIN_PW)
    data = admin.get("/api/v1/hardening/status").json()["data"]
    assert data["switches"]["ai"] == "off" and data["owners"] == {"active_owners": 1, "warn_single_owner": True}
    assert _signed_in(app, "sam", STAFF_PW).get("/api/v1/hardening/status").status_code == 403
    assert _client(app).get("/api/v1/hardening/status").status_code in (401, 403)


def test_the_ransomware_look_through_the_whole_app(tmp_path, monkeypatch):
    monkeypatch.setattr("floormon.watch.ransom.default_forbidden", lambda: [])      # the temp folder is under AppData
    folder = tmp_path / "shared"
    folder.mkdir()
    (folder / "a.txt").write_text("hello", encoding="utf-8")
    app, accounts, _ = _app()
    admin = _signed_in(app, "ada", ADMIN_PW)
    staff = _signed_in(app, "sam", STAFF_PW)
    assert staff.get("/api/v1/ransom").status_code == 200
    assert staff.post("/api/v1/ransom/settings", json={"on": True, "folders": []}).status_code == 403
    assert _signed_in(app, "mint", MEMBER_PW).get("/api/v1/ransom").status_code == 403
    assert admin.post("/api/v1/ransom/settings", json={"on": True, "folders": [{"label": "Shared", "path": "C:\\"}]}).status_code == 400
    done = admin.post("/api/v1/ransom/settings", json={"on": True, "folders": [{"label": "Shared", "path": str(folder)}]})
    assert done.status_code == 200 and done.json()["data"]["folders"][0]["label"] == "Shared"
    first = admin.post("/api/v1/ransom/scan", json={}).json()["data"]
    assert first["opened"] == [] and first["last_look"][str(folder.resolve())]["files"] == 1


def test_another_machine_cannot_lock_a_person_out():
    service = AccountService(MemoryRepo())
    service.create_first_owner("boss", "Boss", OWNER_PW)
    for _ in range(service_module.FAILS_BEFORE_LOCK):
        with pytest.raises(AccountError):
            service.login("boss", "wrong-password-x", "192.168.1.50")
    with pytest.raises(AccountError, match="too_many_attempts"):
        service.login("boss", OWNER_PW, "192.168.1.50")
    assert service.login("boss", OWNER_PW)                       # at the server itself
    assert service.login("boss", OWNER_PW, "192.168.1.51")
    service.confirm_password("boss", OWNER_PW)


def test_guessing_one_name_from_many_machines_still_ends():
    service = AccountService(MemoryRepo())
    service.create_first_owner("boss", "Boss", OWNER_PW)
    for n in range(service_module.NAME_FAILS):
        with pytest.raises(AccountError):
            service.login("boss", "wrong-password-x", f"10.0.0.{n}")
    with pytest.raises(AccountError, match="too_many_attempts"):
        service.login("boss", OWNER_PW, "10.9.9.9")
    assert service.login("boss", OWNER_PW)                       # at the server itself
