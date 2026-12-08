"""
tests/floormon/test_server_page.py
----------------------------------
Switching the staff door at run time, what the "Server" page may change and who
may change it, the parts staff may use, and the real server's start-up wiring on
a throwaway database.  Everything listens on 127.0.0.1 only.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_server_page.py -q
"""
from __future__ import annotations

import asyncio
import json
import socket
import ssl
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from floormon.accounts import passwords
from floormon.accounts.repo import MemoryRepo
from floormon.accounts.service import AccountService
from floormon.lan import app as lan_app
from floormon.lan import control
from floormon.lan.control import Controller, LanError
from floormon.server import auth, lan_api, run
from floormon.server.app import create_app
from floormon.server.run import _LabStore

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://127.0.0.1:8765"
URL = "https://192.168.1.10:8443"
OWNER_PW, STAFF_PW = "owner-test-pass-71", "staff-test-pass-54"
ALL = {"report": True, "mine": True, "answers": True, "news": True, "guides": False, "tech": False,
       "files": False}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("FM_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.setenv("FM_GOOGLE_CLIENT_FILE", str(tmp_path / "no-google.json"))
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)
    saved = auth._CURRENT_VERIFIER
    yield
    auth.inject_verifier(saved)


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def listening(port):
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


class Doors:
    """A controller whose staff page is the real one, on this machine only."""

    def __init__(self, tmp_path, addresses=("127.0.0.1",), from_command=None):
        self.tmp = tmp_path
        self.made: list[str] = []
        self.accounts = AccountService(MemoryRepo())
        boss = self.accounts.create_first_owner("boss", "Boss", OWNER_PW)
        self.accounts.create_user(boss, username="mint", name="Mint", role="dept_member", dept="it",
                                  password=STAFF_PW)
        self.accounts.repo.update_user("mint", must_change=False)
        self.addresses = list(addresses)
        self.controller = self.new(from_command)

    def new(self, from_command=None):
        from floormon.server.work_api import build_service
        work = build_service(_LabStore(), {}, None, self.accounts)

        def make(url, parts):
            self.made.append(url)
            return lan_app.create_lan_app(repo=self.accounts.repo, work=work, base_url=url, parts=parts)

        return Controller(folder=self.tmp / "keys", publish=self.tmp / "out" / "ca.crt",
                          kit=self.tmp / "out" / "agent-kit", make_app=make,
                          from_command=from_command, addresses=lambda: self.addresses)

    async def on(self, port, parts=None, address="127.0.0.1"):
        return await self.controller.apply(True, address, port, ALL if parts is None else parts)

    async def off(self, port):
        return await self.controller.apply(False, "127.0.0.1", port, {})

    def client(self, port):
        trusted = ssl.create_default_context(cafile=str(self.tmp / "out" / "ca.crt"))
        return httpx.AsyncClient(verify=trusted, trust_env=False, timeout=5,
                                 base_url=f"https://127.0.0.1:{port}",
                                 headers={"origin": f"https://127.0.0.1:{port}"})


def run_async(coroutine):
    return asyncio.run(asyncio.wait_for(coroutine, 60))


def code(awaitable_error) -> str:
    return awaitable_error.value.code


# ── the controller ──────────────────────────────────────────────────────────

def test_shut_until_asked(tmp_path):
    async def scenario():
        doors = Doors(tmp_path)
        await doors.controller.start_saved()
        state = doors.controller.state()
        assert not state["running"] and not state["enabled"] and state["url"] == ""
        assert doors.controller.certificate() is None and doors.made == []
        assert not (tmp_path / "keys").exists()

    run_async(scenario())


def test_on_off_and_on_again_after_a_restart(tmp_path):
    async def scenario():
        doors, port = Doors(tmp_path), free_port()
        state = await doors.on(port)
        assert state["running"] and state["url"] == f"https://127.0.0.1:{port}" and state["fingerprint"]
        assert (tmp_path / "out" / "agent-kit" / "vissanix-ca.crt").is_file()
        async with doors.client(port) as client:
            assert (await client.get("/health")).status_code == 200
        await doors.controller.close()                      # the system stops
        assert not listening(port) and doors.controller.url == ""

        again = doors.new()                                 # and starts again
        await again.start_saved()
        assert again.url == f"https://127.0.0.1:{port}" and listening(port)
        await again.apply(False, "127.0.0.1", port, {})
        assert not listening(port) and again.state()["enabled"] is False
        third = doors.new()
        await third.start_saved()
        assert third.url == "" and not listening(port)

    run_async(scenario())


def test_parts_change_without_reopening(tmp_path):
    async def scenario():
        doors, port = Doors(tmp_path), free_port()
        await doors.on(port)
        task = doors.controller._task
        async with doors.client(port) as client:
            signed = await client.post("/api/login", json={"username": "mint", "password": STAFF_PW})
            assert signed.json()["data"]["parts"] == ALL
            assert (await client.post("/api/tickets", json={"title": "one"})).status_code == 201
            state = await doors.on(port, {"report": False})
            assert state["parts"] == {**ALL, "report": False} and doors.controller._task is task
            refused = await client.post("/api/tickets", json={"title": "two"})
            assert refused.status_code == 403 and refused.json()["error"]["code"] == "part_off"
            assert len((await client.get("/api/tickets")).json()["data"]["tickets"]) == 1
        assert len(doors.made) == 1
        await doors.controller.close()
        kept = json.loads((tmp_path / "keys" / "settings.json").read_text(encoding="utf-8"))
        assert kept["parts"]["report"] is False and kept["enabled"] is True

    run_async(scenario())


def test_moving_to_another_port(tmp_path):
    async def scenario():
        doors, first, second = Doors(tmp_path), free_port(), free_port()
        await doors.on(first)
        state = await doors.on(second)
        assert state["url"].endswith(str(second)) and listening(second) and not listening(first)
        await doors.controller.close()

    run_async(scenario())


@pytest.mark.parametrize("sent", [
    b"",                                                          # connected, says nothing
    b"GET /health HTTP/1.1\r\nHost: x\r\n",                       # half a request
    b"POST /api/login HTTP/1.1\r\nHost: {host}\r\nOrigin: https://{host}\r\n"
    b"Content-Type: application/json\r\nContent-Length: 500\r\n\r\n{{"])      # a body that never ends
def test_turning_off_drops_whoever_is_connected(tmp_path, sent):
    async def scenario():
        doors, port = Doors(tmp_path), free_port()
        await doors.on(port)
        trusted = ssl.create_default_context(cafile=str(tmp_path / "out" / "ca.crt"))
        reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=trusted)
        if sent:
            writer.write(sent.replace(b"{host}", f"127.0.0.1:{port}".encode()).replace(b"{{", b"{"))
            await writer.drain()
        await asyncio.sleep(0.3)
        started = asyncio.get_running_loop().time()
        await doors.off(port)                  # nobody can hold the door open
        assert asyncio.get_running_loop().time() - started < 5
        assert not listening(port)
        try:
            left = await asyncio.wait_for(reader.read(), 5)
        except (ConnectionError, ssl.SSLError):
            left = b""
        assert b"200" not in left
        writer.close()

    run_async(scenario())


def test_a_body_sent_too_slowly_is_given_up(tmp_path, monkeypatch):
    monkeypatch.setattr(lan_app, "BODY_SEC", 0.5)

    async def scenario():
        doors, port = Doors(tmp_path), free_port()
        await doors.on(port)
        trusted = ssl.create_default_context(cafile=str(tmp_path / "out" / "ca.crt"))
        reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=trusted)
        host = f"127.0.0.1:{port}"
        writer.write((f"POST /api/login HTTP/1.1\r\nHost: {host}\r\nOrigin: https://{host}\r\n"
                      "Content-Type: application/json\r\nContent-Length: 500\r\n\r\n{").encode())
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), 5)
        assert b"408" in line
        writer.close()
        await doors.controller.close()

    run_async(scenario())


def test_a_busy_port_leaves_things_as_they_were(tmp_path):
    async def scenario():
        doors, port = Doors(tmp_path), free_port()
        await doors.on(port)
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen()
            with pytest.raises(LanError) as caught:
                await doors.on(taken.getsockname()[1])
            assert code(caught) == "port_busy"
        assert doors.controller.url.endswith(str(port)) and listening(port)
        assert doors.controller.state()["port"] == port
        await doors.controller.close()

    run_async(scenario())


def test_a_busy_port_the_first_time_saves_nothing(tmp_path):
    async def scenario():
        doors = Doors(tmp_path)
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen()
            with pytest.raises(LanError):
                await doors.on(taken.getsockname()[1])
        assert not doors.controller.url and not (tmp_path / "keys" / "settings.json").exists()

    run_async(scenario())


@pytest.mark.parametrize("change, expected", [
    ({"enabled": "yes"}, "bad_request"), ({"enabled": None}, "bad_request"),
    ({"parts": None}, "bad_request"), ({"parts": {"chat": True}}, "bad_request"),
    ({"parts": {"report": 1}}, "bad_request"), ({"port": "8443"}, "bad_port"),
    ({"port": 80}, "bad_port"), ({"port": 70000}, "bad_port"), ({"port": True}, "bad_port"),
    ({"address": None}, "bad_address"), ({"address": "192.168.77.77"}, "bad_address"),
    ({"address": "0.0.0.0"}, "bad_address"), ({"address": "8.8.8.8"}, "bad_address")])
def test_bad_changes_open_nothing(tmp_path, change, expected):
    async def scenario():
        # Even listed as this computer's, a public or catch-all address is refused.
        doors = Doors(tmp_path, ("127.0.0.1", "0.0.0.0", "8.8.8.8"))
        if change.get("address") == "0.0.0.0" or change.get("address") == "8.8.8.8":
            doors.addresses = ["127.0.0.1", change["address"]]
        args = {"enabled": True, "address": "127.0.0.1", "port": free_port(), "parts": ALL, **change}
        with pytest.raises(LanError) as caught:
            await doors.controller.apply(**args)
        assert code(caught) == expected and doors.made == [] and not doors.controller.url

    run_async(scenario())


def test_the_computers_address_changed(tmp_path):
    async def scenario():
        doors, port = Doors(tmp_path), free_port()
        await doors.on(port)
        doors.addresses = ["192.168.5.5"]
        assert doors.controller.state()["error"] == "" or doors.controller.state()["running"]
        await doors.controller.close()
        again = doors.new()
        await again.start_saved()
        state = again.state()
        assert not state["running"] and state["error"] == "address_gone" and state["enabled"]
        assert not listening(port)

    run_async(scenario())


def test_the_start_command_decides_the_address(tmp_path):
    async def scenario():
        saved, asked = free_port(), free_port()
        doors = Doors(tmp_path)
        await doors.on(saved, {"answers": False})
        await doors.controller.close()
        started = doors.new({"address": "127.0.0.1", "port": asked})
        await started.start_saved()
        assert started.url.endswith(str(asked)) and not listening(saved)
        assert started.state()["from_command"] and started.parts()["answers"] is False
        await started.close()

    run_async(scenario())


@pytest.mark.parametrize("content", [
    "not json", "[]", '{"enabled": "true", "address": 5, "port": "x", "parts": 3}',
    '{"enabled": true, "port": 22}'])
def test_a_damaged_settings_file(tmp_path, content):
    (tmp_path / "keys").mkdir(parents=True)
    (tmp_path / "keys" / "settings.json").write_text(content, encoding="utf-8")
    state = Doors(tmp_path).controller.state()
    assert state["port"] == control.DEFAULT_PORT and state["parts"] == ALL and not state["running"]


def test_certificates_that_cannot_be_made(tmp_path):
    async def scenario():
        (tmp_path / "keys").write_text("a file where the folder should be")
        doors = Doors(tmp_path)
        with pytest.raises(LanError) as caught:
            await doors.on(free_port())
        assert code(caught) == "certificate_failed"

    run_async(scenario())


def test_found_addresses_are_private():
    for address in control.local_addresses():
        assert address.startswith(("10.", "172.", "192.168.")), address


# ── the parts, at the door ──────────────────────────────────────────────────

def test_hidden_answers_and_lists():
    accounts = AccountService(MemoryRepo())
    boss = accounts.create_first_owner("boss", "Boss", OWNER_PW)
    accounts.create_user(boss, username="mint", name="Mint", role="dept_member", dept="it", password=STAFF_PW)
    accounts.repo.update_user("mint", must_change=False)
    from floormon.server.work_api import build_service
    work = build_service(_LabStore(), {}, None, accounts)
    number = work.report("mint", "Mint", {"title": "printer"})["ticket_id"]
    row = work.triage.save("boss", number, {"verdict": "human", "action": "", "device": "", "summary": "s",
                                            "cause": "", "steps": [], "questions": [], "tools": [],
                                            "draft": "d"}, "p", "m", False)
    work.triage.decide("boss", number, row["triage_id"], "approve", "คำตอบลับ")
    parts = dict(ALL)
    door = lan_app.create_lan_app(repo=accounts.repo, work=work, base_url=URL, parts=lambda: parts)
    client = TestClient(door, base_url=URL, client=("192.168.1.50", 1), headers={"origin": URL})
    client.post("/api/login", json={"username": "mint", "password": STAFF_PW})
    assert client.get("/api/tickets").json()["data"]["tickets"][0]["reply"] == "คำตอบลับ"
    parts["answers"] = False
    hidden = client.get("/api/tickets")
    assert hidden.json()["data"]["tickets"][0]["reply"] == "" and "คำตอบลับ" not in hidden.text
    parts["mine"] = False
    assert client.get("/api/tickets").json()["error"]["code"] == "part_off"
    assert client.get("/api/me").json()["data"]["parts"] == {**ALL, "mine": False, "answers": False}
    assert client.post("/api/tickets", json={"title": "still"}).status_code == 201
    assert client.post("/api/password", json={"current": STAFF_PW, "new": "fresh-words-here-12"}).status_code == 200


# ── the page's routes ───────────────────────────────────────────────────────

class Stand:
    """Stands in for the controller: records what it is told."""

    def __init__(self, folder):
        self.applied: list = []
        self.url = ""
        self.fail = ""
        self.cert = folder / "ca.crt"

    def state(self):
        return {"running": bool(self.url), "enabled": bool(self.url), "address": "192.168.1.10",
                "port": 8443, "addresses": ["192.168.1.10"], "parts": dict(ALL), "url": self.url,
                "error": "", "from_command": False, "fingerprint": "", "agent_kit": ""}

    def needs_opening(self, enabled, address, port):
        return enabled and not self.url

    async def apply(self, enabled, address, port, parts):
        if self.fail:
            raise LanError(self.fail, 409)
        self.applied.append((enabled, address, port, parts))
        self.url = f"https://{address}:{port}" if enabled else ""
        return self.state()

    def certificate(self):
        return self.cert if self.cert.is_file() else None


class Site:
    def __init__(self, tmp_path, controller=True):
        self.accounts = AccountService(MemoryRepo())
        boss = self.accounts.create_first_owner("boss", "Boss", OWNER_PW)
        for name, role in (("ada", "it_admin"), ("sam", "it_staff"), ("mint", "dept_member")):
            self.accounts.create_user(boss, username=name, name=name.title(), role=role, dept="it",
                                      password=STAFF_PW)
            self.accounts.repo.update_user(name, must_change=False)
        self.store = _LabStore()
        self.stand = Stand(tmp_path)
        self.app = create_app(
            store=self.store, floor_data={"rooms": [], "devices": [], "links": []},
            accounts=self.accounts, monitoring=True, public_base_url=ORIGIN,
            allowed_origins=frozenset({ORIGIN}), lan_url=lambda: self.stand.url)
        if controller:
            self.app.state.lan = self.stand

    def signed(self, name):
        client = TestClient(self.app, base_url=ORIGIN, client=("127.0.0.1", 50000), headers={"origin": ORIGIN})
        password = OWNER_PW if name == "boss" else STAFF_PW
        assert client.post("/api/v1/auth/login",
                           json={"username": name, "password": password}).status_code == 200
        return client


PATH = "/api/v1/server/lan"
ON = {"enabled": True, "address": "192.168.1.10", "port": 8443, "parts": ALL}


def error(reply):
    return reply.json()["error"]["code"]


def test_looking_and_changing(tmp_path):
    site = Site(tmp_path)
    boss, sam = site.signed("boss"), site.signed("sam")
    assert sam.get(PATH).json()["data"]["can_change"] is False
    assert error(sam.post(PATH, json=ON)) == "not_an_approver"
    done = boss.post(PATH, json=ON)
    assert done.status_code == 200 and done.json()["data"]["url"] == "https://192.168.1.10:8443"
    assert site.stand.applied == [(True, "192.168.1.10", 8443, ALL)]
    assert site.signed("ada").get(PATH).json()["data"]["can_change"] is True
    row = [r for r in site.store.list_audit(20) if r.action == "lan_settings"][0]
    assert row.actor == "boss" and row.detail["port"] == 8443 and row.detail["parts"] == "answers,mine,news,report"


def test_invitations_follow_the_switch(tmp_path):
    site = Site(tmp_path)
    boss = site.signed("boss")
    assert error(boss.post("/api/v1/users/mint/invite", json={})) == "lan_off"
    assert boss.get("/api/v1/users").json()["data"]["lan"] is False
    boss.post(PATH, json=ON)
    made = boss.post("/api/v1/users/mint/invite", json={})
    assert made.json()["data"]["url"].startswith("https://192.168.1.10:8443/join#")
    assert boss.get("/api/v1/computers").json()["data"]["server"] == "https://192.168.1.10:8443"
    boss.post(PATH, json={**ON, "enabled": False})
    assert error(boss.post("/api/v1/users/mint/invite", json={})) == "lan_off"
    assert error(boss.post("/api/v1/computers", json={"name": "x"})) == "lan_off"


def test_opening_needs_a_recent_sign_in_but_closing_does_not(tmp_path, monkeypatch):
    site = Site(tmp_path)
    boss = site.signed("boss")
    monkeypatch.setattr(lan_api, "_fresh", lambda session: False)
    assert error(boss.post(PATH, json=ON)) == "sign_in_again" and site.stand.applied == []
    assert boss.post(PATH, json={**ON, "enabled": False}).status_code == 200
    site.stand.url = "https://192.168.1.10:8443"          # already open
    assert boss.post(PATH, json={**ON, "parts": {"report": False}}).status_code == 200


@pytest.mark.parametrize("headers", [{"origin": "https://evil.example"}, {"x-forwarded-for": "1.2.3.4"}])
def test_only_from_these_pages_here(tmp_path, headers):
    site = Site(tmp_path)
    assert site.signed("boss").post(PATH, json=ON, headers=headers).status_code == 403
    assert site.stand.applied == []


def test_staff_members_and_strangers(tmp_path):
    site = Site(tmp_path)
    site.stand.cert.write_text("CERT")
    for client in (site.signed("mint"),
                   TestClient(site.app, base_url=ORIGIN, client=("127.0.0.1", 1), headers={"origin": ORIGIN})):
        for reply in (client.get(PATH), client.post(PATH, json=ON), client.get(PATH + "/certificate")):
            assert reply.status_code in (401, 403)
    assert site.stand.applied == []


def test_the_certificate_to_hand_out(tmp_path):
    site = Site(tmp_path)
    sam = site.signed("sam")
    assert sam.get(PATH + "/certificate").status_code == 404
    site.stand.cert.write_text("CERT")
    found = sam.get(PATH + "/certificate")
    assert found.text == "CERT" and "vissanix-ca.crt" in found.headers["content-disposition"]


def test_a_refused_change_is_said_and_recorded(tmp_path):
    site = Site(tmp_path)
    site.stand.fail = "port_busy"
    reply = site.signed("boss").post(PATH, json=ON)
    assert reply.status_code == 409 and error(reply) == "port_busy"
    row = [r for r in site.store.list_audit(20) if r.action == "lan_settings"][0]
    assert row.detail["result"] == "port_busy"


def test_without_a_controller(tmp_path):
    site = Site(tmp_path, controller=False)
    boss = site.signed("boss")
    assert boss.get(PATH).json()["data"] == {"available": False}
    assert error(boss.post(PATH, json=ON)) == "not_available"
    assert boss.get(PATH + "/certificate").status_code == 404


# ── the real server's start-up ──────────────────────────────────────────────

def _secret(name):
    path = ROOT / "deploy" / "db" / "secrets" / name
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


@pytest.fixture
def database():
    from floormon.store.migration_runner import for_database
    from tests.floormon import pgsuper
    superuser, app_role = (pgsuper.password() if pgsuper.usable() else ""), _secret("fm_control_password")
    with socket.socket() as probe:
        probe.settimeout(1)
        up = probe.connect_ex(("127.0.0.1", 5432)) == 0
    if not (up and superuser and app_role):
        pytest.skip("no PostgreSQL where the superuser password works (set FM_TEST_PG_SUPERUSER_FILE)")
    import psycopg
    from psycopg.conninfo import make_conninfo

    def dsn(user, password, name):
        return make_conninfo(host="127.0.0.1", port=5432, user=user, password=password, dbname=name)

    name = f"fm_test_{uuid.uuid4().hex[:12]}"
    try:
        with psycopg.connect(dsn("postgres", superuser, "postgres"), autocommit=True) as admin:
            admin.execute(f"CREATE DATABASE {name} TEMPLATE template0 ENCODING 'UTF8'")
        with psycopg.connect(dsn("postgres", superuser, name), autocommit=True) as conn:
            for file in sorted((ROOT / "floormon" / "store" / "migrations").glob("*.sql")):
                conn.execute(for_database(file.read_text(encoding="utf-8"), name))
        from floormon.accounts.pg_repo import PgRepo
        from floormon.store.pg_store import PgStore
        store = PgStore.from_dsn(dsn("fm_control", app_role, name))
        try:
            AccountService(PgRepo(store.pool)).create_first_owner("boss", "Boss", OWNER_PW)
        finally:
            store.close()
        yield name
    finally:
        with psycopg.connect(dsn("postgres", superuser, "postgres"), autocommit=True) as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def test_the_real_server_opens_and_shuts_its_door(database, monkeypatch, tmp_path):
    """run.main() builds the app; its start-up makes the controller and the Server page drives it."""
    port, door_port = free_port(), free_port()
    for name in ("FM_DEV_STUB_AUTH", "FM_MOCK_API", "FM_SERVER_HOST", "FM_IRC_HOST", "FM_LAB_SCENARIO",
                 "FM_FLOOR_AI", "FM_MONITOR_FLOORS", "FM_PUBLIC_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    for name, value in {"FM_AUTH": "password", "FM_STORE": "postgres", "FM_PG_DB": database,
                        "FM_SERVER_PORT": str(port), "FM_USER_FLOORS_DIR": str(tmp_path / "floors"),
                        "FM_EMAIL_CONFIG": str(tmp_path / "email.json"),
                        "FM_LAN_BIND": "127.0.0.1", "FM_LAN_PORT": str(door_port)}.items():
        monkeypatch.setenv(name, value)
    # Certificates and the folder for computers go to the test's own place.
    real = control.Controller.__init__

    def here(self, **kwargs):
        kwargs.update(publish=tmp_path / "out" / "ca.crt", kit=tmp_path / "out" / "kit",
                      addresses=lambda: ["127.0.0.1"])
        real(self, **kwargs)

    monkeypatch.setattr(control.Controller, "__init__", here)
    built: list = []
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: built.append(app))
    run.main()
    base = f"http://127.0.0.1:{port}"
    with TestClient(built[0], base_url=base, client=("127.0.0.1", 50000), headers={"origin": base}) as client:
        assert listening(door_port)                        # asked for by the start command
        assert client.post("/api/v1/auth/login",
                           json={"username": "boss", "password": OWNER_PW}).status_code == 200
        state = client.get(PATH).json()["data"]
        assert state["running"] and state["url"] == f"https://127.0.0.1:{door_port}" and state["from_command"]
        trusted = ssl.create_default_context(cafile=str(tmp_path / "out" / "ca.crt"))
        with httpx.Client(verify=trusted, trust_env=False, timeout=5) as staff:
            assert staff.get(state["url"] + "/health").status_code == 200
        off = client.post(PATH, json={"enabled": False, "address": "127.0.0.1", "port": door_port, "parts": {}})
        assert off.status_code == 200 and not off.json()["data"]["running"]
        assert not listening(door_port)
        on = client.post(PATH, json={"enabled": True, "address": "127.0.0.1", "port": door_port,
                                     "parts": {"report": True}})
        assert on.status_code == 200, on.text
        assert listening(door_port)
    assert not listening(door_port)                        # shut down with the system
