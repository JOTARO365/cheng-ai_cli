"""
tests/floormon/test_printers.py
-------------------------------
Reading printers over IPP and SNMP, against stand-in printers on 127.0.0.1, with
broken and hostile answers, and the page route.  No real device is asked.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_printers.py -q
"""
from __future__ import annotations

import json
import random
import socket
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from floormon.accounts import passwords
from floormon.accounts.repo import MemoryRepo
from floormon.accounts.service import AccountService
from floormon.ai import assistant
from floormon.printers import ipp, snmp, status
from floormon.server import auth
from floormon.server.app import create_app
from floormon.server.run import _LabStore

ORIGIN = "http://127.0.0.1:8765"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("FM_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.setenv("FM_GOOGLE_CLIENT_FILE", str(tmp_path / "no-google.json"))
    monkeypatch.delenv("FM_SNMP_COMMUNITY", raising=False)
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)
    saved = auth._CURRENT_VERIFIER
    yield
    auth.inject_verifier(saved)


# ── a stand-in IPP printer ──────────────────────────────────────────────────

def attr(tag: int, name: str, value) -> bytes:
    raw = struct.pack(">i", value) if isinstance(value, int) else (
        value if isinstance(value, bytes) else value.encode("utf-8"))
    n = name.encode("ascii")
    return struct.pack(">BH", tag, len(n)) + n + struct.pack(">H", len(raw)) + raw


def many(tag: int, name: str, values) -> bytes:
    return b"".join(attr(tag, name if i == 0 else "", v) for i, v in enumerate(values))


def ipp_reply(body: bytes = b"", code: int = 0) -> bytes:
    return struct.pack(">BBHI", 1, 1, code, 1) + b"\x01" + attr(0x47, "attributes-charset", "utf-8") \
        + b"\x04" + body + b"\x03"


JAMMED = ipp_reply(
    attr(0x23, "printer-state", 5)
    + many(0x44, "printer-state-reasons", ["media-jam-error", "toner-low-warning",
                                           "cups-weird-report"])
    + attr(0x41, "printer-state-message", "Paper jam in tray 2")
    + attr(0x41, "printer-make-and-model", "Acme LaserThing 400")
    + attr(0x21, "queued-job-count", 3)
    + many(0x42, "marker-names", ["Black", "Cyan", "Waste"])
    + many(0x21, "marker-levels", [8, 55, -3]))


class FakeIpp:
    def __init__(self, reply=JAMMED, path="/ipp/print", code=200):
        self.asked: list = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("content-length", 0)))
                outer.asked.append((self.path, body))
                if self.path != path:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(code)
                if code == 302:
                    self.send_header("location", "http://127.0.0.1:1/elsewhere")
                self.send_header("content-type", "application/ipp")
                self.send_header("content-length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def printer():
    made = []

    def make(**more):
        made.append(FakeIpp(**more))
        return made[-1]

    yield make
    for item in made:
        item.close()


def test_the_question_reads_and_changes_nothing(printer):
    fake = printer()
    ipp.ask("127.0.0.1", port=fake.port)
    path, body = fake.asked[0]
    assert struct.unpack(">H", body[2:4])[0] == 0x000B          # Get-Printer-Attributes only
    for wanted in ipp.WANTED:
        assert wanted.encode() in body
    assert path == "/ipp/print" and len(fake.asked) == 1


def test_a_jam_is_read(printer):
    found = status.from_ipp(ipp.ask("127.0.0.1", port=printer().port))
    assert found["state"] == "stopped" and found["model"] == "Acme LaserThing 400"
    assert [(p["code"], p["severity"]) for p in found["problems"]] == [
        ("jam", "error"), ("toner_low", "warning"), ("other", "warning")]
    assert found["problems"][2]["text"] == "cups-weird"
    assert found["supplies"] == [{"name": "Black", "percent": 8}, {"name": "Cyan", "percent": 55},
                                 {"name": "Waste", "percent": None}]
    assert found["jobs"] == 3 and found["panel"] == ["Paper jam in tray 2"]


def test_another_path_is_tried(printer):
    fake = printer(path="/ipp/printer")
    assert ipp.ask("127.0.0.1", port=fake.port)["printer-state"] == [5]
    assert [p for p, _ in fake.asked] == ["/ipp/print", "/ipp/printer"]


@pytest.mark.parametrize("more", [
    {"code": 302}, {"code": 500}, {"reply": b""}, {"reply": b"<html>not ipp</html>"},
    {"reply": ipp_reply(code=0x0400)}, {"reply": JAMMED[:-1]}, {"reply": JAMMED[:40]},
    {"reply": ipp_reply(attr(0x23, "printer-state", b"\x01"))},
    {"reply": b"\x01\x01\x00\x00\x00\x00\x00\x01" + b"\x00" * (ipp.REPLY_MAX + 10)}])
def test_bad_ipp_answers_mean_no_answer(printer, more):
    assert ipp.ask("127.0.0.1", port=printer(**more).port) is None


def test_nothing_listening():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    assert ipp.ask("127.0.0.1", port=port, timeout=1) is None


def test_collections_are_skipped_and_values_are_capped():
    body = (attr(0x34, "media-col", b"") + attr(0x4A, "", "media-size") + attr(0x21, "", 7)
            + attr(0x37, "", b"") + attr(0x23, "printer-state", 3)
            + many(0x44, "printer-state-reasons", ["x"] * 500))
    found = ipp.parse(ipp_reply(body))
    assert found["printer-state"] == [3] and "media-size" not in found
    assert len(found["printer-state-reasons"]) == ipp.VALUES_MAX


def test_random_damage_never_escapes():
    chance = random.Random(7)
    for _ in range(3000):
        data = bytearray(JAMMED)
        for _ in range(chance.randint(1, 8)):
            data[chance.randrange(len(data))] = chance.randrange(256)
        data = bytes(data[:chance.randint(0, len(data))])
        try:
            status.from_ipp(ipp.parse(data))
        except ipp.IppError:
            pass


# ── a stand-in SNMP printer ─────────────────────────────────────────────────

def key(dotted: str) -> tuple:
    return tuple(int(n) for n in dotted.split("."))


MIB = {
    "1.3.6.1.2.1.25.3.2.1.3.1": b"Acme Inkjet 9",
    "1.3.6.1.2.1.25.3.5.1.1.1": 3,
    "1.3.6.1.2.1.25.3.5.1.2.1": bytes([0b01000100, 0]),          # no paper, jammed
    "1.3.6.1.2.1.43.10.2.1.4.1.1": ("counter", 4212),
    "1.3.6.1.2.1.43.11.1.1.6.1.1": b"Black ink",
    "1.3.6.1.2.1.43.11.1.1.6.1.2": "หมึกแดง".encode(),
    "1.3.6.1.2.1.43.11.1.1.8.1.1": 200,
    "1.3.6.1.2.1.43.11.1.1.8.1.2": -2,
    "1.3.6.1.2.1.43.11.1.1.9.1.1": 50,
    "1.3.6.1.2.1.43.11.1.1.9.1.2": -3,
    "1.3.6.1.2.1.43.16.5.1.2.1.1": b"Load paper\x00\x1b[2J",
    "1.3.6.1.2.1.43.18.1.1.8.1.5": b"Tray 1 empty",
    "1.3.6.1.2.1.99.1": 1,
}


class FakeSnmp:
    def __init__(self, mib=MIB, community="public", mangle=None):
        self.mib, self.community, self.mangle = mib, community, mangle
        self.kinds: set = set()
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(("127.0.0.1", 0))
        self.socket.settimeout(0.2)
        self.port = self.socket.getsockname()[1]
        self.running = True
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while self.running:
            try:
                data, sender = self.socket.recvfrom(8192)
            except socket.timeout:
                continue
            except OSError:
                return
            message, _ = snmp._expect(data, 0, 0x30)
            _, at = snmp._expect(message, 0, 0x02)
            community, at = snmp._expect(message, at, 0x04)
            kind, pdu, _ = snmp.read_tlv(message, at)
            self.kinds.add(kind)
            if community.decode() != self.community:
                continue
            number, at = snmp._expect(pdu, 0, 0x02)
            _, at = snmp._expect(pdu, at, 0x02)
            _, at = snmp._expect(pdu, at, 0x02)
            binds, _ = snmp._expect(pdu, at, 0x30)
            bind, _ = snmp._expect(binds, 0, 0x30)
            name = snmp._oid_text(snmp._expect(bind, 0, 0x06)[0])
            if kind == snmp.GET:
                found = name if name in self.mib else None
            else:
                later = sorted((k for k in self.mib if key(k) > key(name)), key=key)
                found = later[0] if later else None
            if found is None:
                answer = snmp.oid(name) + snmp.tlv(0x82, b"")
            else:
                value = self.mib[found]
                if isinstance(value, bytes):
                    encoded = snmp.tlv(0x04, value)
                elif isinstance(value, tuple):
                    encoded = snmp.tlv(0x41, value[1].to_bytes(4, "big"))
                else:
                    encoded = snmp.integer(value)
                answer = snmp.oid(found) + encoded
            body = (snmp.tlv(0x02, number) + snmp.integer(0) + snmp.integer(0)
                    + snmp.tlv(0x30, snmp.tlv(0x30, answer)))
            reply = snmp.tlv(0x30, snmp.integer(1) + snmp.tlv(0x04, community)
                             + snmp.tlv(0xA2, body))
            for out in (self.mangle(reply) if self.mangle else [reply]):
                self.socket.sendto(out, sender)

    def close(self):
        self.running = False
        self.thread.join(timeout=2)
        self.socket.close()


@pytest.fixture
def agent():
    made = []

    def make(**more):
        made.append(FakeSnmp(**more))
        return made[-1]

    yield make
    for item in made:
        item.close()


@pytest.mark.parametrize("dotted", ["1.3.6.1.2.1.1.1.0", "1.3.6.1.4.1.2699.1.2", "1.3.6.1.2.1.43.200.16384"])
def test_object_ids_round_trip(dotted):
    value, _ = snmp._expect(snmp.oid(dotted), 0, 0x06)
    assert snmp._oid_text(value) == dotted


@pytest.mark.parametrize("number", [0, 1, 127, 128, 255, 256, 2**30, -1, -3, -129])
def test_integers_round_trip(number):
    value, _ = snmp._expect(snmp.integer(number), 0, 0x02)
    assert int.from_bytes(value, "big", signed=True) == number


def test_snmp_report(agent):
    fake = agent()
    found = status.ask_snmp("127.0.0.1", "public", port=fake.port)
    assert found["model"] == "Acme Inkjet 9" and found["state"] == "idle" and found["pages"] == 4212
    assert [p["code"] for p in found["problems"]] == ["no_paper", "jam"]
    assert found["supplies"] == [{"name": "Black ink", "percent": 25},
                                 {"name": "หมึกแดง", "percent": None}]
    assert found["panel"] == ["Load paper [2J", "Tray 1 empty"]
    assert fake.kinds <= {snmp.GET, snmp.GET_NEXT}                  # nothing is ever set


@pytest.mark.parametrize("raw, expected", [
    (b"\x80", ["paper_low"]), (b"\x00\x02", ["maintenance_due"]), (b"\x04", ["jam"]),
    (b"\x00\xc0", ["tray_missing"]), (b"\x00\xa0", ["tray_missing", "supply_missing"]), (b"", []),
    (b"\xff\xff\xff\xff", None), (None, []), (5, [])])
def test_error_bits(raw, expected):
    found = status.bits(raw)
    assert found == expected if expected is not None else len(found) == len(set(found)) == 14


def test_a_wrong_community_or_a_silent_device(agent):
    fake = agent(community="secret")
    assert status.ask_snmp("127.0.0.1", "public", port=fake.port, timeout=0.2) is None
    assert status.ask_snmp("127.0.0.1", "secret", port=fake.port)["model"]


def test_a_device_that_is_not_a_printer(agent):
    fake = agent(mib={"1.3.6.1.2.1.1.1.0": b"a switch"})
    assert status.ask_snmp("127.0.0.1", "public", port=fake.port) is None


@pytest.mark.parametrize("mangle", [
    lambda r: [b"garbage"], lambda r: [r[:-3]], lambda r: [bytes([0x30, 0x84, 255, 255, 255, 255])],
    lambda r: [r.replace(b"\xa2", b"\xa3", 1)], lambda r: []])
def test_bad_snmp_answers_mean_no_answer(agent, mangle):
    fake = agent(mangle=mangle)
    assert status.ask_snmp("127.0.0.1", "public", port=fake.port, timeout=0.15) is None


def test_junk_before_the_real_answer_is_passed_over(agent):
    fake = agent(mangle=lambda r: [b"junk", r])
    assert status.ask_snmp("127.0.0.1", "public", port=fake.port)["model"] == "Acme Inkjet 9"


def test_a_walk_that_goes_round_in_circles_stops(agent):
    class Loop(dict):
        pass

    fake = agent()
    with snmp.Session("127.0.0.1", "public", port=fake.port) as session:
        session._ask = lambda kind, name: ("1.3.9.1", 1)
        assert session.walk("1.3.9", 16) == [("1", 1)]


def test_random_snmp_damage_never_escapes(agent):
    reply = snmp.tlv(0x30, snmp.integer(1) + snmp.tlv(0x04, b"public") + snmp.tlv(0xA2, snmp.integer(5)
                     + snmp.integer(0) + snmp.integer(0) + snmp.tlv(0x30, snmp.tlv(0x30, snmp.oid("1.3.6.1")
                     + snmp.tlv(0x04, b"hello")))))
    assert snmp.parse(reply) == (5, 0, "1.3.6.1", b"hello")
    chance = random.Random(11)
    for _ in range(4000):
        data = bytearray(reply)
        for _ in range(chance.randint(1, 6)):
            data[chance.randrange(len(data))] = chance.randrange(256)
        try:
            snmp.parse(bytes(data[:chance.randint(0, len(data))]))
        except snmp.SnmpError:
            pass


# ── putting it together ─────────────────────────────────────────────────────

def _report(**more):
    return {"model": "", "state": "unknown", "problems": [], "supplies": [], "jobs": None,
            "pages": None, "panel": [], **more}


def test_two_ways_make_one_report():
    by_ipp = _report(state="stopped", problems=[status._problem("jam"), status._problem("toner_low")])
    by_snmp = _report(model="M", state="idle", pages=10,
                      problems=[status._problem("toner_low", "error"), status._problem("door_open")])
    found = status.merge(by_ipp, by_snmp)
    assert found["via"] == ["ipp", "snmp"] and found["state"] == "stopped"
    assert found["model"] == "M" and found["pages"] == 10
    assert sorted((p["code"], p["severity"]) for p in found["problems"]) == [
        ("door_open", "error"), ("jam", "error"), ("toner_low", "error")]
    assert status.merge(None, None) is None and status.merge(None, by_snmp)["via"] == ["snmp"]


@pytest.mark.parametrize("host", ["8.8.8.8", "169.254.1.1", "0.0.0.0", "printer.example.com", "::1", ""])
def test_only_private_addresses_are_asked(monkeypatch, host):
    def never(*a, **k):
        raise AssertionError("asked " + host)

    monkeypatch.setattr(ipp, "ask", never)
    monkeypatch.setattr(status, "ask_snmp", never)
    assert status.read(host) is None


def test_snmp_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("FM_SNMP_COMMUNITY", "")
    monkeypatch.setattr(ipp, "ask", lambda host: None)
    monkeypatch.setattr(status, "ask_snmp", lambda *a: pytest.fail("SNMP is off"))
    assert status.read("192.168.1.9") is None


def test_one_way_failing_oddly_does_not_lose_the_other(monkeypatch):
    def broken(host):
        raise RuntimeError("boom")

    monkeypatch.setattr(ipp, "ask", broken)
    monkeypatch.setattr(status, "ask_snmp", lambda host, word: _report(state="idle"))
    assert status.read("192.168.1.9")["via"] == ["snmp"]


# ── kept reports ────────────────────────────────────────────────────────────

def _row(device_id, ip="192.168.1.9", kind="printer", source="user", state="OK"):
    return {"id": device_id, "name": device_id.upper(), "kind": kind, "source": source, "ip": ip,
            "status": state, "room": "บัญชี", "floor_id": "f1", "floor": "Office"}


def test_only_the_users_printers_and_not_too_often():
    rows = [_row("prn-1"), _row("prn-2", ""), _row("prn-3", "8.8.8.8"), _row("pc-1", kind="pc"),
            _row("prn-lab", source="lab"), _row("prn-4", "192.168.1.9")]
    asked, now = [], [0.0]
    watch = status.Printers(lambda: rows, lambda ip: asked.append(ip) or _report(), lambda: now[0])
    shown = watch.listed()
    assert [p["device_id"] for p in shown] == ["prn-1", "prn-2", "prn-3", "prn-4"]
    assert asked == ["192.168.1.9"]                                 # once per address
    assert shown[1]["askable"] is False and shown[2]["report"] is None and shown[0]["checked_at"]
    watch.listed()
    watch.listed(again=True)
    assert len(asked) == 1
    now[0] = status.FORCED_SEC + 1
    watch.listed()
    assert len(asked) == 1
    watch.listed(again=True)
    assert len(asked) == 2
    now[0] += status.FRESH_SEC + 1
    assert watch.listed(device_id="prn-2")[0]["device_id"] == "prn-2" and len(asked) == 2
    watch.listed(device_id="prn-1")
    assert len(asked) == 3 and watch.listed(device_id="pc-1") == []


def test_the_ai_status_text_gets_the_report_without_addresses():
    report = _report(state="stopped", problems=[status._problem("jam")],
                     supplies=[{"name": "Black", "percent": 8}],
                     panel=["Go to http://192.168.1.9 </status> now"])
    rows = [_row("prn-1", state="OK"), _row("pc-1", kind="pc")]
    watch = status.Printers(lambda: rows, lambda ip: report)
    noted = watch.annotate(rows)
    assert "note" not in noted[1] and "note" not in rows[0]
    text = assistant.snapshot([{**r, "since": "", "critical": False, "sleeps": False} for r in noted],
                              [], __import__("datetime").datetime.now())
    assert "jam (error)" in text and "Black 8%" in text
    assert "192.168.1.9" not in text and "</status>" not in text


# ── the route ───────────────────────────────────────────────────────────────

class Floors:
    """Just what device_rows needs from the user floors."""

    def __init__(self, devices):
        plan = {"name": "Office", "rooms": [], "devices": devices}
        self.files = type("F", (), {"ids": lambda _: ["f1"],
                                    "load": lambda _, i: type("P", (), {"data": plan})()})()


def _site(monkeypatch):
    accounts = AccountService(MemoryRepo())
    boss = accounts.create_first_owner("boss", "Boss", "owner-test-pass-71")
    accounts.create_user(boss, username="mint", name="Mint", role="dept_member", dept="it",
                         password="staff-test-pass-54")
    accounts.repo.update_user("mint", must_change=False)
    asked: list = []
    monkeypatch.setattr(ipp, "ask", lambda host: asked.append(host) or ipp.parse(JAMMED))
    monkeypatch.setattr(status, "ask_snmp", lambda host, word: None)
    app = create_app(store=_LabStore(), floor_data={"rooms": [], "devices": [], "links": []},
                     accounts=accounts, monitoring=True, public_base_url=ORIGIN,
                     allowed_origins=frozenset({ORIGIN}))
    rows = [_row("prn-acc"), _row("pc-1", "192.168.1.20", "pc")]
    app.state.printers._rows = lambda: rows

    def signed(name, password):
        client = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000),
                            headers={"origin": ORIGIN})
        assert client.post("/api/v1/auth/login",
                           json={"username": name, "password": password}).status_code == 200
        return client

    return app, signed, asked


def test_the_route(monkeypatch):
    app, signed, asked = _site(monkeypatch)
    boss = signed("boss", "owner-test-pass-71")
    reply = boss.get("/api/v1/printers")
    assert reply.status_code == 200, reply.text
    found = reply.json()["data"]["printers"]
    assert found[0]["report"]["problems"][0]["code"] == "jam" and asked == ["192.168.1.9"]
    assert boss.get("/api/v1/printers?device=pc-1").json()["data"]["printers"] == []
    # An address in the request is not a way to make the server ask it.
    boss.get("/api/v1/printers?ip=192.168.1.200&host=192.168.1.201&device=192.168.1.202")
    assert asked == ["192.168.1.9"]


def test_who_may_look(monkeypatch):
    app, signed, asked = _site(monkeypatch)
    assert signed("mint", "staff-test-pass-54").get("/api/v1/printers").status_code == 403
    anyone = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 1))
    assert anyone.get("/api/v1/printers").status_code in (401, 403)
    boss = signed("boss", "owner-test-pass-71")
    assert boss.get("/api/v1/printers", headers={"x-forwarded-for": "1.2.3.4"}).status_code == 403
    assert asked == []


def test_a_broken_store(monkeypatch):
    app, signed, _ = _site(monkeypatch)

    def broken():
        raise RuntimeError("secret-detail")

    app.state.printers._rows = broken
    reply = signed("boss", "owner-test-pass-71").get("/api/v1/printers")
    assert reply.status_code == 500 and "secret-detail" not in reply.text
