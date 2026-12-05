"""
tests/floormon/test_watch.py
----------------------------
Backups that must keep arriving and things that run out: what may be entered,
each kind of look (files in a temporary folder, certificates and ports on
127.0.0.1, a stand-in resolver), telling once, and the routes.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_watch.py -q
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import socket
import ssl
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

from floormon.accounts import passwords
from floormon.accounts.repo import MemoryRepo
from floormon.accounts.service import AccountService
from floormon.lan import certs
from floormon.server import auth
from floormon.server.app import create_app
from floormon.server.run import _LabStore
from floormon.watch import book as book_module
from floormon.watch import checks
from floormon.watch.book import WatchBook
from floormon.watch.checks import WatchError
from floormon.work import notices

ORIGIN = "http://127.0.0.1:8765"
NOW = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
FOLDER = "D:\\Backup" if os.name == "nt" else "/srv/backup"
MB = 1024 * 1024


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("FM_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.setenv("FM_GOOGLE_CLIENT_FILE", str(tmp_path / "no-google.json"))
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)
    saved = auth._CURRENT_VERIFIER
    yield
    auth.inject_verifier(saved)


def backup(**more):
    return {"kind": "backup", "name": "Files", "path": FOLDER, **more}


def dated(expires="2027-06-01", **more):
    return {"kind": "date", "name": "Domain", "expires": expires, **more}


def refused(data) -> str:
    with pytest.raises(WatchError) as caught:
        checks.settings(data)
    return caught.value.code


# ── what may be entered ─────────────────────────────────────────────────────

def test_defaults_are_filled_in():
    found = checks.settings(backup())
    assert found["pattern"] == "*" and found["every_hours"] == 26 and found["restore_every_days"] == 0
    assert checks.settings({"kind": "cert", "name": "web", "host": "intranet.local"})["port"] == 443
    assert checks.settings({"kind": "dns", "name": "d", "host": "a.example", "expect": "::1"})["expect"] == "::1"
    assert "extra" not in checks.settings(dated(extra=1, command="x"))


@pytest.mark.parametrize("data, code", [
    (None, "bad_kind"), ([], "bad_kind"), ({"kind": "shell"}, "bad_kind"),
    (dated(name=""), "bad_name"), (dated(name="x" * 81), "bad_name"), (dated(name="a\nb"), "bad_name"),
    (dated(name=5), "bad_name"), (dated(expires="01/06/2027"), "bad_expires"),
    (dated(expires="2027-13-01"), "bad_expires"), (dated(expires="20270601"), "bad_expires"),
    (dated(expires=""), "bad_expires"), (dated(warn_days=0), "bad_warn_days"),
    (dated(warn_days="30"), "bad_warn_days"), (dated(warn_days=True), "bad_warn_days"),
    (backup(path=""), "bad_path"), (backup(path="Backup"), "bad_path"),
    (backup(pattern="..\\*"), "bad_pattern"), (backup(pattern="a/b"), "bad_pattern"),
    (backup(every_hours=0), "bad_every_hours"), (backup(min_mb=-1), "bad_min_mb"),
    (backup(restore_every_days=5000), "bad_restore_every_days"),
    (backup(last_restore="yesterday"), "bad_last_restore"),
    ({"kind": "port", "name": "p", "host": "a b"}, "bad_host"),
    ({"kind": "port", "name": "p", "host": "http://x"}, "bad_host"),
    ({"kind": "port", "name": "p", "host": "169.254.169.254"}, "bad_host"),
    ({"kind": "port", "name": "p", "host": "0.0.0.0"}, "bad_host"),
    ({"kind": "port", "name": "p", "host": "224.0.0.1"}, "bad_host"),
    ({"kind": "port", "name": "p", "host": "x", "port": 0}, "bad_port"),
    ({"kind": "port", "name": "p", "host": "x", "port": 70000}, "bad_port"),
    ({"kind": "dns", "name": "d", "host": "x", "expect": "nonsense"}, "bad_expect")])
def test_what_is_refused(data, code):
    assert refused(data) == code


@pytest.mark.skipif(os.name != "nt", reason="Windows paths")
@pytest.mark.parametrize("path, good", [
    ("D:\\Backup", True), ("d:/backup/sql", True), ("\\\\nas\\backup", True),
    ("\\\\192.168.1.5\\share\\sql", True), ("\\\\?\\C:\\x", False), ("\\\\.\\pipe\\x", False),
    ("\\\\nas", False), ("C:", False), ("D:\\Backup\\..\\Windows", False), ("\\Backup", False)])
def test_windows_folders(path, good):
    if good:
        assert checks.settings(backup(path=path))["path"].startswith(path[:2].replace("/", "\\"))
    else:
        assert refused(backup(path=path)) == "bad_path"


@pytest.mark.parametrize("address, local", [
    ("192.168.1.5", True), ("10.1.1.1", True), ("172.20.0.9", True), ("127.0.0.1", True),
    ("fe80::1", True), ("fd00::5", True), ("8.8.8.8", False), ("2606:4700::1111", False),
    ("169.254.169.254", False)])
def test_a_share_is_opened_only_on_the_local_network(address, local):
    answer = lambda host, port: [(None, None, None, "", (address, port))]      # noqa: E731
    assert checks._private_share("\\\\server\\share", answer) is local


def test_a_share_with_any_outside_address_or_none_is_refused():
    mixed = lambda h, p: [(0, 0, 0, "", ("192.168.1.5", p)), (0, 0, 0, "", ("8.8.8.8", p))]   # noqa: E731

    def unknown(host, port):
        raise OSError("no such host")

    assert checks._private_share("\\\\s\\x", mixed) is False
    assert checks._private_share("\\\\s\\x", unknown) is False
    assert checks._private_share("\\\\s\\x", lambda h, p: []) is False
    assert checks._private_share("D:\\Backup", unknown) is True


@pytest.mark.skipif(os.name != "nt", reason="Windows shares")
def test_an_outside_share_is_never_touched(monkeypatch):
    monkeypatch.setattr(checks, "_private_share", lambda path: False)
    monkeypatch.setattr(checks.os, "scandir", lambda *a: pytest.fail("opened the share"))
    item = checks.settings(backup(path="\\\\evil.example\\share"))
    assert checks.look_backup(item, NOW)["codes"] == ["share_not_local"]


# ── backups ─────────────────────────────────────────────────────────────────

def put(folder, name, size, hours_ago):
    path = folder / name
    with path.open("wb") as handle:
        handle.truncate(size)
    when = (NOW - timedelta(hours=hours_ago)).timestamp()
    os.utime(path, (when, when))
    return path


def look(folder, **more):
    item = {**checks.settings(backup()), "path": str(folder), **more}
    return checks.look_backup(item, NOW)


def test_a_recent_backup_is_fine(tmp_path):
    put(tmp_path, "a.bak", 10 * MB, 30)
    put(tmp_path, "b.bak", 11 * MB, 5)
    found = look(tmp_path)
    assert found["state"] == "ok" and found["codes"] == ["backup_ok"]
    assert found["newest_name"] == "b.bak" and found["age_hours"] == 5 and found["files"] == 2
    assert found["size"] == 11 * MB


def test_late_missing_and_unreachable(tmp_path):
    assert look(tmp_path)["codes"] == ["backup_none"]
    put(tmp_path, "a.bak", MB, 27)
    assert look(tmp_path)["codes"] == ["backup_late"] and look(tmp_path)["state"] == "bad"
    assert look(tmp_path, every_hours=48)["state"] == "ok"
    assert look(tmp_path / "nowhere")["codes"] == ["folder_unreachable"]


def test_only_matching_files_in_the_folder_itself(tmp_path):
    put(tmp_path, "old.BAK", MB, 100)
    put(tmp_path, "new.log", MB, 1)
    (tmp_path / "sub.bak").mkdir()
    put(tmp_path / "sub.bak", "inner.bak", MB, 1)
    found = look(tmp_path, pattern="*.bak")
    assert found["files"] == 1 and found["newest_name"] == "old.BAK" and found["codes"] == ["backup_late"]


@pytest.mark.parametrize("sizes, more, codes", [
    ([100, 100, 100, 40], {}, ["backup_small"]), ([100, 100, 100, 60], {}, ["backup_ok"]),
    ([100, 100, 10], {}, ["backup_ok"]),                       # too few before to know what is usual
    ([100, 100, 100, 0], {}, ["backup_empty"]), ([3, 3], {"min_mb": 5}, ["backup_small"])])
def test_sizes(tmp_path, sizes, more, codes):
    for number, size in enumerate(sizes):
        put(tmp_path, f"{number}.bak", size * MB, len(sizes) - number)
    assert look(tmp_path, **more)["codes"] == codes


def test_restore_tests_come_due(tmp_path):
    put(tmp_path, "a.bak", MB, 1)
    never = look(tmp_path, restore_every_days=90)
    assert never["state"] == "soon" and never["codes"] == ["restore_due"] and never["restore_due"] == ""
    assert look(tmp_path, restore_every_days=90, last_restore="2026-10-01")["state"] == "ok"
    late = look(tmp_path, restore_every_days=30, last_restore="2026-10-01")
    assert late["codes"] == ["restore_due"] and late["restore_due"] == "2026-10-31"


def test_two_problems_are_both_said(tmp_path):
    put(tmp_path, "a.bak", MB, 100)
    found = look(tmp_path, restore_every_days=30)
    assert found["state"] == "bad" and found["codes"] == ["backup_late", "restore_due"]


# ── certificates, ports, names, dates ───────────────────────────────────────

class TlsServer:
    def __init__(self, certificate, key):
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(certificate, key)
        self.socket = socket.socket()
        self.socket.bind(("127.0.0.1", 0))
        self.socket.listen()
        self.socket.settimeout(0.2)
        self.port = self.socket.getsockname()[1]
        self.running = True
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while self.running:
            try:
                conn, _ = self.socket.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                conn.settimeout(2)
                with self.context.wrap_socket(conn, server_side=True) as secured:
                    secured.recv(1)
            except (OSError, ssl.SSLError):
                conn.close()

    def close(self):
        self.running = False
        self.thread.join(timeout=3)
        self.socket.close()


def own_certificate(tmp_path, days):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "intranet\u202e test")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=400))
            .not_valid_after(now + timedelta(days=days))
            .add_extension(x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .sign(key, hashes.SHA256()))
    (tmp_path / "c.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "k.pem").write_bytes(certs._key_bytes(key))
    return tmp_path / "c.pem", tmp_path / "k.pem"


def cert_item(port, **more):
    return checks.settings({"kind": "cert", "name": "web", "host": "127.0.0.1", "port": port, **more})


@pytest.mark.parametrize("days, state, code", [(200, "ok", "cert_ok"), (10, "soon", "cert_soon"),
                                               (-5, "bad", "cert_expired")])
def test_certificates(tmp_path, days, state, code):
    server = TlsServer(*own_certificate(tmp_path, days))
    try:
        found = checks.look_cert(cert_item(server.port), datetime.now(timezone.utc))
    finally:
        server.close()
    assert (found["state"], found["codes"]) == (state, [code]) and abs(found["days"] - days) <= 1
    assert found["trusted"] is False and found["subject"] == "intranet  test"


def test_a_trusted_certificate_is_said_to_be(tmp_path):
    made = certs.ensure("127.0.0.1", tmp_path / "keys", tmp_path / "ca.crt")
    server = TlsServer(made["certificate"], made["key"])
    try:
        trust = ssl.create_default_context(cafile=str(made["authority"]))
        found = checks.look_cert(cert_item(server.port), datetime.now(timezone.utc), trust)
    finally:
        server.close()
    assert found["trusted"] is True and found["state"] == "ok" and "VISSANIX LAN" in found["issuer"]


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_ports_and_dead_certificate_hosts():
    port = free_port()
    item = {"kind": "port", "name": "p", "host": "127.0.0.1", "port": port}
    assert checks.look_port(item, NOW)["codes"] == ["port_closed"]
    assert checks.look_cert(cert_item(port), NOW)["codes"] == ["unreachable"]
    with socket.socket() as server:
        server.bind(("127.0.0.1", port))
        server.listen()
        assert checks.look_port(item, NOW)["codes"] == ["port_open"]
        assert checks.look_cert(cert_item(port), NOW)["codes"] == ["unreachable"]   # not TLS


def test_names():
    item = checks.settings({"kind": "dns", "name": "d", "host": "intranet.local", "expect": "192.168.1.10"})
    answer = lambda *rows: (lambda h, p: [(0, 0, 0, "", (r, 0)) for r in rows])    # noqa: E731
    assert checks.look_dns(item, NOW, answer("192.168.1.10", "192.168.1.10"))["addresses"] == ["192.168.1.10"]
    assert checks.look_dns(item, NOW, answer("10.0.0.1"))["codes"] == ["dns_unexpected"]
    assert checks.look_dns(item, NOW, answer())["codes"] == ["dns_no_answer"]

    def broken(h, p):
        raise OSError("nope")

    assert checks.look_dns(item, NOW, broken)["codes"] == ["dns_no_answer"]


@pytest.mark.parametrize("expires, code, days", [("2027-06-01", "date_ok", 182), ("2026-12-31", "date_soon", 30),
                                                 ("2026-12-01", "date_soon", 0), ("2026-11-30", "date_passed", -1)])
def test_dates(expires, code, days):
    found = checks.look_date(checks.settings(dated(expires)), NOW)
    assert found["codes"] == [code] and found["days"] == days


# ── the list ────────────────────────────────────────────────────────────────

class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


def test_told_when_it_gets_worse_and_once():
    clock = Clock()
    book = WatchBook(None, clock=clock)
    book.add(dated("2027-02-01"))
    assert book.check() == []
    clock.now = datetime(2027, 1, 10, tzinfo=timezone.utc)
    assert [f["state"] for f in book.check()] == ["soon"]
    assert book.check() == []
    clock.now = datetime(2027, 3, 1, tzinfo=timezone.utc)
    assert [f["codes"] for f in book.check()] == [["date_passed"]]
    assert book.check() == []


def test_trouble_that_ends_can_be_told_again():
    state = {"now": "bad"}
    book = WatchBook(None, looks={"date": lambda item, now: {"state": state["now"], "codes": ["x"]}})
    book.add(dated())
    assert len(book.check()) == 1
    state["now"] = "unknown"
    assert book.check() == []
    state["now"] = "bad"
    assert book.check() == []                          # not knowing is not "fine again"
    state["now"] = "ok"
    assert book.check() == []
    state["now"] = "bad"
    assert len(book.check()) == 1


def test_a_look_that_hangs_or_breaks_does_not_stop_the_rest():
    release = threading.Event()
    calls = {"slow": 0}

    def slow(item, now):
        calls["slow"] += 1
        release.wait(5)
        return {"state": "ok", "codes": ["port_open"]}

    def broken(item, now):
        raise RuntimeError("boom")

    book = WatchBook(None, patience=0.2, looks={"date": checks.look_date, "port": slow, "dns": broken})
    for data in (dated(), {"kind": "port", "name": "p", "host": "x"}, {"kind": "dns", "name": "n", "host": "x"}):
        book.add(data)
    started = time.monotonic()
    book.check()
    book.check()
    assert time.monotonic() - started < 3 and calls["slow"] == 1          # not piled up
    found = {r["kind"]: r["result"]["codes"] for r in book.listed()["items"]}
    assert found == {"date": ["date_ok"], "port": ["no_reply_in_time"], "dns": ["check_failed"]}
    release.set()


def test_removed_while_being_looked_at():
    book = WatchBook(None)

    def look_and_remove(item, now):
        book.remove(1)
        return {"state": "bad", "codes": ["x"]}

    book._looks = {"date": look_and_remove}
    book.add(dated())
    assert book.check() == [] and book.listed()["items"] == []


def test_the_worst_come_first_and_one_can_be_checked_alone():
    book = WatchBook(None, clock=Clock())
    fine = book.add(dated("2028-01-01", name="b-fine"))
    book.add(dated("2026-01-01", name="z-passed"))
    book.add(dated("2026-12-05", name="a-soon"))
    book.check(only=fine)
    assert [r["result"] is not None for r in book.listed()["items"]].count(True) == 1
    book.check()
    assert [r["name"] for r in book.listed()["items"]] == ["z-passed", "a-soon", "b-fine"]


def test_restores_and_removal():
    clock = Clock()
    book = WatchBook(None, clock=clock, looks={"backup": lambda i, n: {"state": "ok", "codes": []},
                                               "date": checks.look_date})
    number = book.add(backup(restore_every_days=30))
    assert book.restored(number) == "Files"
    assert book.listed()["items"][0]["last_restore"] == "2026-12-01"
    other = book.add(dated())
    for call, args, code in ((book.restored, (other,), "bad_kind"), (book.restored, (99,), "not_found"),
                             (book.remove, (99,), "not_found")):
        with pytest.raises(WatchError) as caught:
            call(*args)
        assert caught.value.code == code
    assert book.remove(number) == "Files" and len(book.listed()["items"]) == 1
    assert book.add(dated()) == other + 1                 # numbers are not reused while others live


def test_the_list_has_an_end():
    book = WatchBook(None)
    for _ in range(book_module.ITEMS_MAX):
        book.add(dated())
    with pytest.raises(WatchError, match="too_many"):
        book.add(dated())


def test_kept_between_runs(tmp_path):
    path = tmp_path / "watch" / "checks.json"
    book = WatchBook(path, clock=Clock())
    book.add(dated("2026-01-01"))
    assert len(book.check()) == 1
    again = WatchBook(path, clock=Clock())
    assert again.listed()["items"][0]["result"]["codes"] == ["date_passed"] and again.check() == []


@pytest.mark.parametrize("content", ["not json", "[]", '{"items": 5}', ""])
def test_a_damaged_file_is_kept_aside_not_written_over(tmp_path, content):
    path = tmp_path / "checks.json"
    path.write_text(content, encoding="utf-8")
    book = WatchBook(path)
    assert book.listed()["items"] == []
    book.add(dated())
    assert (tmp_path / "checks.json.unreadable").read_text(encoding="utf-8") == content


def test_damaged_entries_are_left_out(tmp_path):
    path = tmp_path / "checks.json"
    good = {"id": 2, "settings": checks.settings(dated())}
    path.write_text(json.dumps({"items": [5, {"id": 1, "settings": {"kind": "shell"}}, good]}), encoding="utf-8")
    assert [r["id"] for r in WatchBook(path).listed()["items"]] == [2]


def test_a_list_that_cannot_be_saved_is_said(tmp_path):
    (tmp_path / "watch").write_text("a file")
    with pytest.raises(WatchError, match="cannot_save"):
        WatchBook(tmp_path / "watch" / "checks.json").add(dated())


@pytest.mark.parametrize("language", ["th", "en"])
@pytest.mark.parametrize("state", ["soon", "bad"])
def test_notices_read_well(language, state):
    kind, params = book_module.notice_of({"id": 1, "name": "ฐานข้อมูล", "state": state,
                                          "codes": ["backup_late", "restore_due"]})
    subject, detail = notices.render(kind, params, language)
    assert "ฐานข้อมูล" in subject and "{" not in subject + detail
    assert "backup_late" not in detail and "restore_due" not in detail


CODES = ("backup_ok", "backup_late", "backup_none", "backup_empty", "backup_small", "restore_due",
         "folder_unreachable", "share_not_local", "cert_ok", "cert_soon", "cert_expired", "unreachable",
         "port_open", "port_closed", "dns_ok", "dns_no_answer", "dns_unexpected", "date_ok", "date_soon",
         "date_passed", "no_reply_in_time", "check_failed")


@pytest.mark.parametrize("language", ["th", "en"])
def test_every_code_has_words(language):
    from pathlib import Path
    folder = Path(__file__).parents[2] / "floormon" / "viewer" / "i18n"
    words = json.loads((folder / f"{language}.json").read_text(encoding="utf-8"))
    source = Path(checks.__file__).read_text(encoding="utf-8") + Path(book_module.__file__).read_text(encoding="utf-8")
    for code in CODES:
        assert f'"{code}"' in source and words.get("watch.c_" + code), code


def test_the_watch_tells_and_survives_trouble():
    book = WatchBook(None, clock=Clock())
    book.add(dated("2026-01-01"))
    told: list = []
    rounds = {"n": 0}
    real = book.check

    def check():
        rounds["n"] += 1
        if rounds["n"] == 1:
            raise RuntimeError("boom")
        return real()

    book.check = check

    async def scenario():
        task = asyncio.create_task(book_module.watch(book, lambda k, p: told.append(k), every=0.02))
        while rounds["n"] < 4:
            await asyncio.sleep(0.02)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(asyncio.wait_for(scenario(), 20))
    assert told == ["watch_bad"]


# ── routes ──────────────────────────────────────────────────────────────────

class Site:
    def __init__(self, monkeypatch):
        self.accounts = AccountService(MemoryRepo())
        boss = self.accounts.create_first_owner("boss", "Boss", "owner-test-pass-71")
        for name, role in (("sam", "it_staff"), ("mint", "dept_member")):
            self.accounts.create_user(boss, username=name, name=name.title(), role=role, dept="it",
                                      password="staff-test-pass-54")
            self.accounts.repo.update_user(name, must_change=False)
        self.store = _LabStore()
        self.app = create_app(store=self.store, floor_data={"rooms": [], "devices": [], "links": []},
                              accounts=self.accounts, monitoring=True, public_base_url=ORIGIN,
                              allowed_origins=frozenset({ORIGIN}))
        assert self.app.state.watch.path is None          # nothing is written unless run.py asks
        self.told: list = []
        monkeypatch.setattr(notices, "send", lambda state, kind, params: self.told.append(kind))

    def signed(self, name):
        client = TestClient(self.app, base_url=ORIGIN, client=("127.0.0.1", 50000), headers={"origin": ORIGIN})
        password = "owner-test-pass-71" if name == "boss" else "staff-test-pass-54"
        assert client.post("/api/v1/auth/login",
                           json={"username": name, "password": password}).status_code == 200
        return client


PATH = "/api/v1/watch"


def error(reply):
    return reply.json()["error"]["code"]


def test_the_whole_way(monkeypatch):
    site = Site(monkeypatch)
    boss, sam = site.signed("boss"), site.signed("sam")
    assert sam.get(PATH).json()["data"] == {"items": [], "can_edit": False}
    added = boss.post(PATH, json=dated("2020-01-01"))
    assert added.status_code == 200, added.text
    assert added.json()["data"]["items"][0]["result"]["codes"] == ["date_passed"]
    assert site.told == ["watch_bad"]
    assert error(boss.post(PATH, json={"kind": "date"})) == "bad_name"
    assert error(sam.post(PATH, json=dated())) == "not_an_approver"
    assert error(sam.post(PATH + "/1/remove", json={})) == "not_an_approver"
    assert sam.post(PATH + "/check", json={}).json()["data"]["new"] == 0
    assert error(sam.post(PATH + "/1/restored", json={})) == "bad_kind"
    assert boss.post(PATH + "/1/remove", json={}).json()["data"]["items"] == []
    assert error(boss.post(PATH + "/1/remove", json={})) == "not_found"
    actions = [(r.actor, r.action) for r in site.store.list_audit(20)]
    assert ("boss", "watch_add") in actions and ("boss", "watch_remove") in actions


def test_staff_record_a_restore_test(monkeypatch, tmp_path):
    site = Site(monkeypatch)
    put(tmp_path, "a.bak", MB, 0)
    boss, sam = site.signed("boss"), site.signed("sam")
    boss.post(PATH, json=backup(path=str(tmp_path), restore_every_days=30, every_hours=1488))
    assert site.told == ["watch_soon"]
    done = sam.post(PATH + "/1/restored", json={})
    assert done.status_code == 200 and done.json()["data"]["items"][0]["result"]["state"] == "ok"
    assert ("sam", "restore_tested") in [(r.actor, r.action) for r in site.store.list_audit(20)]


def test_who_and_from_where(monkeypatch):
    site = Site(monkeypatch)
    anyone = TestClient(site.app, base_url=ORIGIN, client=("127.0.0.1", 1), headers={"origin": ORIGIN})
    for client in (site.signed("mint"), anyone):
        for reply in (client.get(PATH), client.post(PATH, json=dated()), client.post(PATH + "/check", json={}),
                      client.post(PATH + "/1/remove", json={}), client.post(PATH + "/1/restored", json={})):
            assert reply.status_code in (401, 403)
    boss = site.signed("boss")
    for headers in ({"origin": "https://evil.example"}, {"x-forwarded-for": "1.2.3.4"}):
        assert boss.post(PATH, json=dated(), headers=headers).status_code == 403
    assert site.app.state.watch.listed()["items"] == []
