"""
tests/floormon/test_lan.py
--------------------------
The staff door on the local network: certificates, what it refuses, who can sign
in, invitation links, and the start command.  Everything listens on 127.0.0.1;
requests from other machines are simulated.  PostgreSQL parts use throwaway
databases and are skipped when cheng_pg is not running.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_lan.py -q
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
import ssl
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from fastapi.testclient import TestClient

from floormon import launch
from floormon.accounts import passwords
from floormon.accounts.repo import MemoryRepo
from floormon.accounts.service import AccountError, AccountService
from floormon.lan import app as lan_app
from floormon.lan import certs, net, server as lan_server
from floormon.server import audit as audit_module
from floormon.server import auth, run
from floormon.server.app import create_app
from floormon.server.run import _LabStore
from floormon.server.work_api import build_service

ROOT = Path(__file__).resolve().parents[2]
URL = "https://192.168.1.10:8443"
ORIGIN = "http://127.0.0.1:8765"
OWNER_PW, STAFF_PW, MEMBER_PW = "owner-test-pass-71", "staff-test-pass-54", "member-test-pass-38"
NEW_PW = "fresh-words-for-testing-9"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("FM_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.setenv("FM_GOOGLE_CLIENT_FILE", str(tmp_path / "no-google.json"))
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)
    saved = auth._CURRENT_VERIFIER
    yield
    auth.inject_verifier(saved)


# ── addresses ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("address", ["192.168.1.5", "10.0.0.1", "172.16.5.4", "172.31.255.1",
                                     "127.0.0.1"])
def test_private_addresses_are_accepted(address):
    assert net.check_bind(address) == address


@pytest.mark.parametrize("address", ["0.0.0.0", "8.8.8.8", "172.32.0.1", "169.254.1.1",
                                     "192.169.0.1", "localhost", "::1", "::", "", "192.168.1"])
def test_every_interface_and_public_addresses_are_refused(address):
    with pytest.raises(ValueError):
        net.check_bind(address)


def test_the_found_address_is_private():
    try:
        found = net.primary_address()
    except ValueError:
        return                                   # a machine with no private network
    assert net.is_lan_or_local(found) and not found.startswith("127.")


# ── certificates ────────────────────────────────────────────────────────────

def _make(tmp_path, address="127.0.0.1", now=None):
    return certs.ensure(address, tmp_path / "keys", tmp_path / "out" / "ca.crt", now)


def test_made_once_and_reused(tmp_path):
    first = _make(tmp_path)
    assert first["made"] == ["authority", "server"]
    assert first["authority"].read_bytes() == (tmp_path / "keys" / "ca.crt").read_bytes()
    assert b"PRIVATE KEY" not in first["authority"].read_bytes()
    again = _make(tmp_path)
    assert again["made"] == [] and again["fingerprint"] == first["fingerprint"]


def test_a_new_address_keeps_the_authority(tmp_path):
    first = _make(tmp_path, "192.168.1.10")
    moved = _make(tmp_path, "192.168.1.77")
    assert moved["made"] == ["server"] and moved["fingerprint"] == first["fingerprint"]


def test_renewed_before_they_run_out(tmp_path):
    _make(tmp_path)
    later = datetime.now(timezone.utc) + timedelta(days=certs.SERVER_DAYS - 10)
    assert _make(tmp_path, now=later)["made"] == ["server"]
    much_later = datetime.now(timezone.utc) + timedelta(days=certs.CA_DAYS)
    assert _make(tmp_path, now=much_later)["made"] == ["authority", "server"]


def test_a_certificate_from_elsewhere_is_replaced(tmp_path):
    _make(tmp_path)
    other = certs.ensure("127.0.0.1", tmp_path / "other", tmp_path / "other.crt")
    (tmp_path / "keys" / "server.crt").write_bytes(other["certificate"].read_bytes())
    assert _make(tmp_path)["made"] == ["server"]


def _handshake(certificate: Path, key: Path, authority: Path | None, name: str):
    """A TLS handshake on this machine, as a client that expects *name*."""
    server_side = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_side.load_cert_chain(certificate, key)
    client_side = ssl.create_default_context(cafile=str(authority) if authority else None)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()

        def answer():
            conn, _ = listener.accept()
            try:
                with server_side.wrap_socket(conn, server_side=True) as secured:
                    secured.recv(1)
            except (ssl.SSLError, OSError):
                conn.close()

        thread = threading.Thread(target=answer, daemon=True)
        thread.start()
        try:
            with socket.create_connection(listener.getsockname(), timeout=5) as raw:
                with client_side.wrap_socket(raw, server_hostname=name) as secured:
                    secured.send(b"x")
        finally:
            thread.join(timeout=5)


def test_a_device_that_trusts_the_authority_connects(tmp_path):
    made = _make(tmp_path)
    _handshake(made["certificate"], made["key"], made["authority"], "127.0.0.1")
    with pytest.raises(ssl.SSLCertVerificationError):          # not trusted: refused
        _handshake(made["certificate"], made["key"], None, "127.0.0.1")
    with pytest.raises(ssl.SSLCertVerificationError):          # another address: refused
        _handshake(made["certificate"], made["key"], made["authority"], "192.168.9.9")


@pytest.mark.parametrize("name", ["bank.example.com", "8.8.8.8"])
def test_even_with_its_key_it_cannot_vouch_for_the_internet(tmp_path, name):
    made = _make(tmp_path)
    folder = tmp_path / "keys"
    ca_key = serialization.load_pem_private_key((folder / "ca.key").read_bytes(), None)
    ca = x509.load_pem_x509_certificate((folder / "ca.crt").read_bytes())
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    try:
        subject = x509.IPAddress(ipaddress.ip_address(name))
    except ValueError:
        subject = x509.DNSName(name)
    forged = (x509.CertificateBuilder()
              .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
              .issuer_name(ca.subject).public_key(key.public_key())
              .serial_number(x509.random_serial_number())
              .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=30))
              .add_extension(x509.SubjectAlternativeName([subject]), critical=False)
              .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
              .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
                             critical=False)
              .sign(ca_key, hashes.SHA256()))
    (tmp_path / "forged.crt").write_bytes(forged.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "forged.key").write_bytes(certs._key_bytes(key))
    with pytest.raises(ssl.SSLCertVerificationError):
        _handshake(tmp_path / "forged.crt", tmp_path / "forged.key", made["authority"], name)


# ── the door ────────────────────────────────────────────────────────────────

class World:
    def __init__(self):
        self.repo = MemoryRepo()
        self.accounts = AccountService(self.repo)
        self.boss = self.accounts.create_first_owner("boss", "Boss", OWNER_PW)
        for username, role, password in (("ada", "it_admin", STAFF_PW), ("sam", "it_staff", STAFF_PW),
                                         ("mint", "dept_member", MEMBER_PW),
                                         ("joe", "dept_member", MEMBER_PW)):
            self.accounts.create_user(self.boss, username=username, name=username.title(), role=role,
                                      dept="it", password=password)
            self.repo.update_user(username, must_change=False)
        self.store = _LabStore()
        self.work = build_service(self.store, {}, None, self.accounts)
        self.time = 0.0
        self.app = lan_app.create_lan_app(
            repo=self.repo, work=self.work, base_url=URL, state=None,
            audit=audit_module.AuditTrail(self.store), clock=lambda: self.time)

    def client(self, address="192.168.1.50", **more):
        headers = {"origin": URL, **more.pop("headers", {})}
        return TestClient(self.app, base_url=URL, client=(address, 50000), headers=headers, **more)

    def signed(self, username="mint", password=MEMBER_PW):
        client = self.client()
        reply = client.post("/api/login", json={"username": username, "password": password})
        assert reply.status_code == 200, reply.text
        return client


def code(reply):
    return reply.json()["error"]["code"]


def test_the_page_and_its_files_are_served():
    client = World().client()
    for path in ("/", "/join", "/staff.js", "/staff.css", "/health"):
        reply = client.get(path)
        assert reply.status_code == 200, path
        assert "default-src 'self'" in reply.headers["content-security-policy"]
        assert reply.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("path", [
    "/api/v1/status", "/api/v1/tickets", "/api/v1/users", "/api/v1/devices", "/api/v1/auth/login",
    "/api/v1/auditlog", "/api/v1/ai/ask", "/api/v1/floorplans", "/viewer/app.html",
    "/viewer/login.html", "/floors/rpd/building.json", "/docs", "/openapi.json", "/redoc",
    "/auth/google/start", "/ingest/events", "/staff.html", "/../app.py", "/%2e%2e/app.py",
    "/web/staff.js"])
def test_nothing_of_the_main_system_is_there(path):
    world = World()
    client = world.signed()
    assert client.get(path).status_code == 404, path
    assert client.post(path, json={}).status_code in (404, 405), path


def test_there_is_no_websocket():
    client = World().client()
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("wss://192.168.1.10:8443/ws") as ws:
            ws.receive_json()


@pytest.mark.parametrize("address", ["8.8.8.8", "100.64.0.1", "203.0.113.5"])
def test_only_the_local_network(address):
    assert World().client(address).get("/").status_code == 403


@pytest.mark.parametrize("headers", [
    {"host": "evil.example"}, {"host": "192.168.1.10:9999"}, {"host": "192.168.1.10"},
    {"x-forwarded-for": "1.2.3.4"}, {"cf-connecting-ip": "1.2.3.4"}, {"forwarded": "for=1.2.3.4"}])
def test_other_names_and_proxies_are_refused(headers):
    reply = World().client().get("/", headers=headers)
    assert reply.status_code == 403
    assert reply.headers["x-frame-options"] == "DENY"


@pytest.mark.parametrize("headers, status", [
    ({"origin": "https://evil.example"}, 403), ({"origin": "null"}, 403),
    ({"origin": "http://192.168.1.10:8443"}, 403)])
def test_writes_come_from_this_page(headers, status):
    reply = World().client(headers=headers).post("/api/login", json={})
    assert reply.status_code == status


def test_writes_without_an_origin_other_methods_types_and_sizes():
    world = World()
    bare = TestClient(world.app, base_url=URL, client=("192.168.1.50", 1))
    assert bare.post("/api/login", json={}).status_code == 403
    client = world.client()
    assert client.put("/api/login", json={}).status_code == 405
    assert client.delete("/api/tickets").status_code == 405
    assert client.post("/api/login", content=b"{}",
                       headers={"content-type": "text/plain"}).status_code == 400
    big = client.post("/api/login", json={"username": "x" * lan_app.BODY_MAX})
    assert big.status_code == 413
    junk = client.post("/api/login", content=b"[1", headers={"content-type": "application/json"})
    assert junk.status_code == 401


def test_a_member_signs_in_with_a_locked_down_cookie():
    reply = World().client().post("/api/login", json={"username": "mint", "password": MEMBER_PW})
    cookie = reply.headers["set-cookie"].lower()
    assert cookie.startswith("__host-fm_staff=")
    for part in ("secure", "httponly", "samesite=strict", "path=/"):
        assert part in cookie
    assert "domain=" not in cookie


@pytest.mark.parametrize("username, password", [
    ("boss", OWNER_PW), ("ada", STAFF_PW), ("sam", STAFF_PW), ("mint", "wrong-wrong-wrong"),
    ("nobody", MEMBER_PW)])
def test_it_accounts_do_not_exist_here(username, password):
    reply = World().client().post("/api/login", json={"username": username, "password": password})
    assert reply.status_code == 401 and code(reply) == "invalid_login"
    assert "set-cookie" not in reply.headers


@pytest.mark.parametrize("name, logged", [
    ("mint", "mint"), ("MINT ", "mint"), ("mypassw0rd.typed", "(unknown)"), ("boss", "(unknown)"),
    ("x" + chr(10) + "forged line", "(unknown)"), ("a" * 500, "(unknown)"), (None, "(unknown)")])
def test_only_a_sensible_name_reaches_the_log(name, logged):
    world = World()
    world.client().post("/api/login", json={"username": name, "password": "wrong-wrong-wrong"})
    row = world.store.list_audit(1)[0]
    assert (row.actor, row.action, row.detail["door"]) == (logged, "login_failed", "lan")


def test_guessing_here_cannot_lock_the_owner_out():
    world = World()
    client = world.client()
    for _ in range(8):
        client.post("/api/login", json={"username": "boss", "password": "guess-guess-guess"})
    assert world.accounts.login("boss", OWNER_PW)[0]


def test_an_it_session_is_nothing_here_and_stays_valid_there():
    world = World()
    token, _ = world.accounts.login("boss", OWNER_PW)
    client = world.client()
    client.cookies.set(lan_app.COOKIE, token)
    assert client.get("/api/me").status_code == 401
    assert client.get("/api/tickets").status_code == 401
    assert world.accounts.session(token)["username"] == "boss"


def test_a_temporary_password_is_replaced_first():
    world = World()
    world.repo.update_user("mint", must_change=True)
    client = world.signed()
    assert client.get("/api/me").json()["data"]["must_change"] is True
    assert code(client.get("/api/tickets")) == "must_change"
    assert code(client.post("/api/tickets", json={"title": "t"})) == "must_change"
    changed = client.post("/api/password", json={"current": MEMBER_PW, "new": NEW_PW})
    assert changed.status_code == 200 and "__Host-" in changed.headers["set-cookie"]
    assert client.get("/api/tickets").status_code == 200


def test_reporting_and_seeing_ones_own(monkeypatch):
    sent = []
    monkeypatch.setattr(lan_app.notices, "send", lambda state, kind, params: sent.append(kind))
    world = World()
    world.app = lan_app.create_lan_app(repo=world.repo, work=world.work, base_url=URL,
                                       state=object(), audit=audit_module.AuditTrail(world.store))
    mint, joe = world.signed("mint"), world.signed("joe")
    made = mint.post("/api/tickets", json={"title": "จอดับ", "detail": "ความลับ", "urgent": True})
    assert made.status_code == 201 and sent == ["ticket_reported"]
    mine = mint.get("/api/tickets").json()["data"]["tickets"]
    assert mine[0]["title"] == "จอดับ" and mine[0]["priority"] == "P2"
    assert not {"device_id", "detail", "assignee"} & set(mine[0])
    assert joe.get("/api/tickets").json()["data"]["tickets"] == []
    rows = [r for r in world.store.list_audit(20) if r.action == "ticket_create"]
    assert rows[0].detail["door"] == "lan" and "ความลับ" not in json.dumps(
        rows[0].detail, ensure_ascii=False)
    assert code(mint.post("/api/tickets", json={})) == "title_required"


def test_signing_out_and_losing_the_role_end_the_session():
    world = World()
    mint, joe = world.signed("mint"), world.signed("joe")
    token = mint.cookies.get(lan_app.COOKIE)
    assert mint.post("/api/logout", json={}).status_code == 200
    mint.cookies.set(lan_app.COOKIE, token)
    assert mint.get("/api/me").status_code == 401
    world.accounts.update_user(world.boss, "joe", {"role": "it_staff"})
    assert joe.get("/api/me").status_code == 401


def test_attempts_are_limited_per_address():
    world = World()
    client = world.client()
    replies = [client.post("/api/invite/check", json={"token": "x" * 30}).status_code
               for _ in range(lan_app.PER_ADDRESS + 3)]
    assert replies.count(429) == 3
    assert world.client("192.168.1.51").post("/api/invite/check", json={}).status_code != 429
    world.time += lan_app.WINDOW_SEC + 1
    assert client.post("/api/invite/check", json={}).status_code != 429


def test_attempts_are_limited_overall():
    attempts = lan_app.Attempts(lambda: 0.0)
    allowed = sum(attempts.allow(f"10.0.{n // 200}.{n % 200}") for n in range(lan_app.ALL_ADDRESSES + 50))
    assert allowed == lan_app.ALL_ADDRESSES


def test_a_broken_store_lets_nobody_in():
    world = World()
    client = world.signed()

    def broken(*args):
        raise RuntimeError("database gone: secret-detail")

    world.repo.get_session = broken
    reply = client.get("/api/tickets")
    assert reply.status_code == 500 and "secret-detail" not in reply.text


# ── invitations ─────────────────────────────────────────────────────────────

def _accept(client, token, password=NEW_PW):
    return client.post("/api/invite/accept", json={"token": token, "password": password})


def test_a_link_sets_the_password_once():
    world = World()
    token, expires = world.accounts.create_invite(world.boss, "mint")
    assert expires - datetime.now(timezone.utc) > timedelta(hours=71)
    client = world.client()
    assert client.post("/api/invite/check", json={"token": token}).json()["data"]["username"] == "mint"
    assert code(_accept(client, token, "short")) == "password_short"     # still usable
    assert _accept(client, token).json()["data"] == {"username": "mint"}
    assert code(_accept(client, token)) == "invite_invalid"
    assert code(client.post("/api/invite/check", json={"token": token})) == "invite_invalid"
    assert world.signed("mint", NEW_PW)
    assert token not in json.dumps([r.detail for r in world.store.list_audit(20)])


def test_accepting_ends_old_sessions_and_the_temporary_password():
    world = World()
    world.repo.update_user("mint", must_change=True)
    before = world.signed()
    token, _ = world.accounts.create_invite(world.boss, "mint")
    _accept(world.client(), token)
    assert before.get("/api/me").status_code == 401
    assert world.signed("mint", NEW_PW).get("/api/tickets").status_code == 200


@pytest.mark.parametrize("token", [None, "", "short", "x" * 43, 12, "x" * 500])
def test_unknown_links(token):
    assert code(_accept(World().client(), token)) == "invite_invalid"


def test_old_links_stop_working():
    world = World()
    first, _ = world.accounts.create_invite(world.boss, "mint")
    second, _ = world.accounts.create_invite(world.boss, "mint")
    client = world.client()
    assert code(_accept(client, first)) == "invite_invalid"
    assert _accept(client, second).status_code == 200
    past = AccountService(world.repo, now=lambda: datetime.now(timezone.utc) - timedelta(hours=73))
    stale, _ = past.create_invite(world.boss, "joe")
    assert code(_accept(client, stale)) == "invite_invalid"


@pytest.mark.parametrize("change", ["disable", "promote", "reset"])
def test_an_admins_change_cancels_the_link(change):
    world = World()
    token, _ = world.accounts.create_invite(world.boss, "mint")
    if change == "reset":
        world.accounts.reset_password(world.boss, "mint", STAFF_PW)
    else:
        world.accounts.update_user(world.boss, "mint", {"status": "disabled"} if change == "disable"
                                   else {"role": "it_staff"})
        if change == "disable":
            world.accounts.update_user(world.boss, "mint", {"status": "active"})
        else:
            world.accounts.update_user(world.boss, "mint", {"role": "dept_member"})
    assert code(_accept(world.client(), token)) == "invite_invalid"


@pytest.mark.parametrize("username, expected", [
    ("boss", "forbidden"), ("sam", "invite_staff_only"), ("ghost", "unknown_user")])
def test_only_staff_are_invited(username, expected):
    world = World()
    ada = world.repo.get_user("ada")
    with pytest.raises(AccountError, match=expected):
        world.accounts.create_invite(ada, username)
    with pytest.raises(AccountError, match="forbidden"):
        world.accounts.create_invite(world.repo.get_user("sam"), "mint")
    assert world.accounts.create_invite(ada, "mint")


def _main(world, lan_url=URL):
    app = create_app(store=world.store, floor_data={}, accounts=world.accounts, monitoring=True,
                     public_base_url=ORIGIN, allowed_origins=frozenset({ORIGIN}), lan_url=lan_url)

    def signed(username, password):
        client = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000),
                            headers={"origin": ORIGIN})
        assert client.post("/api/v1/auth/login",
                           json={"username": username, "password": password}).status_code == 200
        return client

    return signed


def test_the_admin_makes_a_link_on_the_users_page():
    world = World()
    signed = _main(world)
    boss = signed("boss", OWNER_PW)
    assert boss.get("/api/v1/users").json()["data"]["lan"] is True
    reply = boss.post("/api/v1/users/mint/invite", json={})
    assert reply.status_code == 201
    url = reply.json()["data"]["url"]
    base, token = url.split("#")
    assert base == URL + "/join" and _accept(world.client(), token).status_code == 200
    rows = world.store.list_audit(20)
    assert any(r.action == "user_invite" for r in rows)
    assert token not in json.dumps([[r.action, r.detail] for r in rows])
    assert signed("sam", STAFF_PW).post("/api/v1/users/mint/invite", json={}).status_code == 403
    far = boss.post("/api/v1/users/mint/invite", json={}, headers={"x-forwarded-for": "1.2.3.4"})
    assert far.status_code == 403


def test_without_the_door_there_are_no_links():
    world = World()
    boss = _main(world, lan_url="")("boss", OWNER_PW)
    assert boss.get("/api/v1/users").json()["data"]["lan"] is False
    reply = boss.post("/api/v1/users/mint/invite", json={})
    assert reply.status_code == 409 and code(reply) == "lan_off"


def test_without_the_table(monkeypatch):
    monkeypatch.setattr(MemoryRepo, "invites_ready", False)
    world = World()
    with pytest.raises(AccountError, match="db_update_needed"):
        world.accounts.create_invite(world.boss, "mint")
    world.accounts.reset_password(world.boss, "mint", STAFF_PW)      # the rest still works
    assert code(_accept(world.client(), "x" * 43)) == "db_update_needed"


# ── the real listener ───────────────────────────────────────────────────────

def _free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_it_serves_https_and_stops(tmp_path):
    made = _make(tmp_path)
    port = _free_port()
    url = f"https://127.0.0.1:{port}"
    world = World()
    door = lan_app.create_lan_app(repo=world.repo, work=world.work, base_url=url)

    async def scenario():
        task = asyncio.create_task(lan_server.serve(
            door, "127.0.0.1", port, str(made["certificate"]), str(made["key"])))
        trusted = ssl.create_default_context(cafile=str(made["authority"]))
        async with httpx.AsyncClient(verify=trusted, trust_env=False, timeout=5) as client:
            for _ in range(50):
                try:
                    reply = await client.get(url + "/health")
                    break
                except httpx.TransportError:
                    await asyncio.sleep(0.1)
            assert reply.status_code == 200 and "server" not in reply.headers
            signed = await client.post(url + "/api/login", headers={"origin": url},
                                       json={"username": "mint", "password": MEMBER_PW})
            assert signed.status_code == 200
            assert (await client.get(url + "/api/tickets")).status_code == 200
        async with httpx.AsyncClient(trust_env=False, timeout=5) as stranger:
            with pytest.raises(httpx.ConnectError):                 # does not know the authority
                await stranger.get(url + "/health")
            with pytest.raises(httpx.TransportError):               # no plain HTTP
                await stranger.get(f"http://127.0.0.1:{port}/health")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        with socket.socket() as after:
            after.settimeout(1)
            assert after.connect_ex(("127.0.0.1", port)) != 0

    asyncio.run(asyncio.wait_for(scenario(), 40))


def test_a_door_that_cannot_open_is_not_fatal(tmp_path):
    made = _make(tmp_path)
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        asyncio.run(asyncio.wait_for(lan_server.serve(
            object(), "127.0.0.1", taken.getsockname()[1], str(made["certificate"]),
            str(made["key"])), 10))
    asyncio.run(asyncio.wait_for(lan_server.serve(
        object(), "127.0.0.1", _free_port(), "missing.crt", "missing.key"), 10))


# ── starting it ─────────────────────────────────────────────────────────────

def test_the_door_is_off_unless_asked_for():
    assert launch.prepare_lan(launch.parse([])) is None
    env = launch.build_env(launch.parse([]), "w", 1, None, {"FM_LAN_BIND": "192.168.1.9"})
    assert "FM_LAN_BIND" not in env                     # a leftover variable opens nothing


def test_the_address_of_this_computer_is_told_without_opening_anything(monkeypatch):
    monkeypatch.setattr(launch, "primary_address", lambda: "192.168.1.20")
    assert launch.address_note() == "192.168.1.20"

    def none():
        raise ValueError("no private network address found")

    monkeypatch.setattr(launch, "primary_address", none)
    assert launch.address_note() is None


def test_asking_for_it(monkeypatch, tmp_path):
    monkeypatch.setattr(launch, "REPO", tmp_path)
    port = _free_port()
    options = launch.parse(["--lan", "127.0.0.1", "--lan-port", str(port)])
    lan = launch.prepare_lan(options)
    assert lan["url"] == f"https://127.0.0.1:{port}"
    assert lan["authority"] == tmp_path / "data" / "lan" / "vissanix-ca.crt"
    assert str(tmp_path / "secrets") in str(lan["key"])
    env = launch.build_env(options, "w", 1, None, {}, lan=lan)
    assert env["FM_LAN_BIND"] == "127.0.0.1" and env["FM_LAN_PORT"] == str(port)
    assert env["FM_SERVER_HOST"] == "127.0.0.1"          # the main system stays here
    told = "\n".join(launch.lan_notes(lan))
    assert "-Profile Private" in told and lan["fingerprint"] in told
    assert launch.parse(["--lan"]).lan == "auto"


@pytest.mark.parametrize("address", ["0.0.0.0", "8.8.8.8", "nonsense"])
def test_a_wrong_address_does_not_start(address):
    with pytest.raises(launch.LaunchError, match="private network"):
        launch.prepare_lan(launch.parse(["--lan", address]))


def test_a_taken_port_does_not_start():
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        options = launch.parse(["--lan", "127.0.0.1", "--lan-port", str(taken.getsockname()[1])])
        with pytest.raises(launch.LaunchError, match="cannot use"):
            launch.prepare_lan(options)


@pytest.mark.parametrize("settings, reason", [
    ({"FM_AUTH": "demo", "FM_LAN_BIND": "192.168.1.10"}, "needs FM_AUTH=password"),
    ({"FM_AUTH": "password", "FM_STORE": "postgres", "FM_LAN_BIND": "0.0.0.0"}, "private network"),
    ({"FM_AUTH": "password", "FM_STORE": "postgres", "FM_LAN_BIND": "8.8.8.8"}, "private network")])
def test_the_server_refuses_unsafe_settings(monkeypatch, settings, reason):
    for name in ("FM_DEV_STUB_AUTH", "FM_MOCK_API", "FM_SERVER_HOST"):
        monkeypatch.delenv(name, raising=False)
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit, match=reason):
        run.main()


# ── PostgreSQL ──────────────────────────────────────────────────────────────

def _secret(name):
    path = ROOT / "deploy" / "db" / "secrets" / name
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def _reachable():
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", 5432)) == 0


@pytest.fixture(scope="module")
def databases():
    """App role DSNs: every migration, and without the invitation one."""
    from floormon.store.migration_runner import for_database
    from tests.floormon import pgsuper
    superuser, app_role = (pgsuper.password() if pgsuper.usable() else ""), _secret("fm_control_password")
    if not (_reachable() and superuser and app_role):
        pytest.skip("no PostgreSQL where the superuser password works (set FM_TEST_PG_SUPERUSER_FILE)")
    import psycopg
    from psycopg.conninfo import make_conninfo

    def dsn(user, password, name):
        return make_conninfo(host="127.0.0.1", port=5432, user=user, password=password, dbname=name)

    names = [f"fm_test_{uuid.uuid4().hex[:12]}" for _ in range(2)]
    files = sorted((ROOT / "floormon" / "store" / "migrations").glob("*.sql"))
    try:
        for name, wanted in zip(names, (files, [f for f in files if "invites" not in f.name])):
            with psycopg.connect(dsn("postgres", superuser, "postgres"), autocommit=True) as admin:
                admin.execute(f"CREATE DATABASE {name} TEMPLATE template0 ENCODING 'UTF8'")
            with psycopg.connect(dsn("postgres", superuser, name), autocommit=True) as conn:
                for file in wanted:
                    conn.execute(for_database(file.read_text(encoding="utf-8"), name))
        yield tuple(dsn("fm_control", app_role, name) for name in names)
    finally:
        with psycopg.connect(dsn("postgres", superuser, "postgres"), autocommit=True) as admin:
            for name in names:
                admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def _pg(databases, index):
    from floormon.accounts.pg_repo import PgRepo
    from floormon.store.pg_store import PgStore
    store = PgStore.from_dsn(databases[index])
    accounts = AccountService(PgRepo(store.pool))
    boss = accounts.create_first_owner("boss", "Boss", OWNER_PW)
    accounts.create_user(boss, username="mint", name="Mint", role="dept_member", dept="it",
                         password=MEMBER_PW)
    return store, accounts, boss


def test_postgres_invitations(databases):
    store, accounts, boss = _pg(databases, 0)
    try:
        first, _ = accounts.create_invite(boss, "mint")
        token, _ = accounts.create_invite(boss, "mint")
        door = AccountService(lan_app.MemberOnly(accounts.repo))
        with pytest.raises(AccountError, match="invite_invalid"):
            door.accept_invite(first, NEW_PW)
        assert door.accept_invite(token, NEW_PW) == "mint"
        with pytest.raises(AccountError, match="invite_invalid"):
            door.accept_invite(token, NEW_PW)
        session, _ = door.login("mint", NEW_PW)
        assert door.session(session)["must_change"] is False
        assert accounts.repo.claim_invite("none", datetime.now(timezone.utc)) is False
        import psycopg
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with store.pool.connection() as conn:
                conn.execute("DELETE FROM fm_invite")
    finally:
        store.close()


def test_postgres_without_the_table(databases):
    store, accounts, boss = _pg(databases, 1)
    try:
        assert accounts.repo.invites_ready is False
        with pytest.raises(AccountError, match="db_update_needed"):
            accounts.create_invite(boss, "mint")
        accounts.reset_password(boss, "mint", STAFF_PW)
        accounts.update_user(boss, "mint", {"status": "disabled"})
    finally:
        store.close()


@pytest.mark.parametrize("path", ["/api/invite/check%0A", "/api/login%0A", "/api/login%00"])
def test_a_control_character_cannot_slip_past_the_attempt_limit(path):
    client = World().client()
    reply = client.post(path, json={"token": "x" * 30})
    assert reply.status_code == 400 and reply.json()["error"]["msg"] == "wrong address"


def test_one_address_cannot_hold_the_door_and_silence_is_cut_off(tmp_path, monkeypatch):
    monkeypatch.setattr(lan_server, "PER_ADDRESS", 2)
    monkeypatch.setattr(lan_server, "HEADER_SEC", 1.5)
    made = certs.ensure("127.0.0.1", tmp_path / "keys", tmp_path / "ca.crt")

    async def hello(scope, receive, send):
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-length", b"2")]})
        await send({"type": "http.response.body", "body": b"ok"})

    async def run():
        server = lan_server.build(hello, str(made["certificate"]), str(made["key"]))
        sock = lan_server.open_socket("127.0.0.1", 0)
        port = sock.getsockname()[1]
        task = asyncio.ensure_future(server.serve(sockets=[sock]))
        context = ssl.create_default_context(cafile=str(tmp_path / "ca.crt"))

        async def connect():
            return await asyncio.open_connection("127.0.0.1", port, ssl=context)

        async def closed(reader):
            try:
                return await asyncio.wait_for(reader.read(), 5) is not None
            except ConnectionError:
                return True

        try:
            while not server.started:
                await asyncio.sleep(0.02)
            silent = await connect()
            slow = await connect()
            slow[1].write(b"GET / HTTP/1.1\r\nHost: x\r\n")     # never finished
            third = await connect()
            started = asyncio.get_running_loop().time()
            assert await closed(third[0])                          # over the share: at once
            assert asyncio.get_running_loop().time() - started < 1.0
            assert await closed(silent[0]) and await closed(slow[0])
            reader, writer = await connect()                       # the places are free again
            for _ in range(2):                                     # and a used one still serves
                writer.write(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
                head = await asyncio.wait_for(reader.readuntil(b"ok"), 5)
                assert head.startswith(b"HTTP/1.1 200")
                await asyncio.sleep(0.5)
            for _, w in (silent, slow, third, (reader, writer)):
                w.close()
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 10)

    asyncio.run(run())
