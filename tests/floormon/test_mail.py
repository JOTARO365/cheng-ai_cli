"""
tests/floormon/test_mail.py
---------------------------
E-mail alerts: settings, SMTP delivery against a throwaway server on this
machine, the outbox, and the API.  Nothing leaves the machine.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_mail.py -q
"""
from __future__ import annotations

import asyncio
import base64
import email
import json
import socket
import socketserver
import threading
import time
from datetime import timedelta
from email.header import decode_header, make_header

import pytest
from fastapi.testclient import TestClient

from floormon.bus import Bus, Event
from floormon.notify import mail
from floormon.notify.mail import (ConfigError, EmailNotifier, MailConfig, compose, deliver,
                                  load_config)
from floormon.server.app import create_app
from floormon.server.auth import _NullVerifier, _StubVerifier
from floormon.server.run import _LabStore

ORIGIN = "http://127.0.0.1:8765"
SECRET = "s3cret-app-pass"


# ── a tiny SMTP server ──────────────────────────────────────────────────────

class _Smtp(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        server = self.server
        say = lambda line: (self.wfile.write(line.encode() + b"\r\n"), self.wfile.flush())
        say("220 test ready")
        sender, recipients = "", []
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            server.commands.append(line)
            word = line.split(" ", 1)[0].upper()
            if word in ("EHLO", "HELO"):
                say("250-test")
                say("250 AUTH PLAIN")
            elif word == "AUTH":
                _, user, password = base64.b64decode(line.split()[2]).split(b"\0")
                good = (user, password) == (b"alerts@example.com", SECRET.encode())
                say("235 ok" if good else "535 bad credentials")
            elif word == "MAIL":
                sender = line
                say("250 ok")
            elif word == "RCPT":
                if "nobody@" in line:
                    say("550 no such user")
                else:
                    recipients.append(line)
                    say("250 ok")
            elif word == "DATA":
                say("354 go")
                body = []
                while (part := self.rfile.readline()) not in (b".\r\n", b""):
                    body.append(part[1:] if part.startswith(b".") else part)
                server.messages.append(email.message_from_bytes(b"".join(body)))
                say("250 queued")
            elif word == "QUIT":
                say("221 bye")
                return
            else:
                say("250 ok")


@pytest.fixture
def smtp():
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Smtp)
    server.daemon_threads = True
    server.handle_error = lambda request, address: None   # a TLS hello is not text
    server.commands, server.messages = [], []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


def _settings(tmp_path, port=2525, password=SECRET, **changes):
    values = {"host": "127.0.0.1", "port": port, "security": "none",
              "from": "alerts@example.com", "to": ["it@example.com"],
              "username": "alerts@example.com", **changes}
    values = {k: v for k, v in values.items() if v is not None}
    path = tmp_path / "email.json"
    path.write_text(json.dumps(values), encoding="utf-8")
    if password is not None:
        (tmp_path / "email_password.txt").write_text(password + "\n", encoding="utf-8-sig")
    return path


def _config(**changes) -> MailConfig:
    base = dict(host="127.0.0.1", port=2525, security="none", sender="a@example.com",
                recipients=("it@example.com",))
    return MailConfig(**{**base, **changes})


def _text(message) -> str:
    return message.get_payload(decode=True).decode("utf-8")


def _subject(message) -> str:
    return str(make_header(decode_header(message["Subject"])))


# ── settings ────────────────────────────────────────────────────────────────

def test_no_file_means_not_configured(tmp_path):
    assert load_config(tmp_path / "email.json") is None


def test_good_settings_with_a_password_file(tmp_path):
    config = load_config(_settings(tmp_path))
    assert config.password == SECRET                  # BOM and newline removed
    assert config.recipients == ("it@example.com",)
    assert config.language == "th" and config.include_sample_floors is False
    assert SECRET not in repr(config)


def test_one_address_may_be_a_string(tmp_path):
    assert load_config(_settings(tmp_path, to="a@example.com")).recipients == ("a@example.com",)


@pytest.mark.parametrize("changes, word", [
    ({"host": None}, "host"),
    ({"port": "587"}, "port"),
    ({"port": 0}, "port"),
    ({"security": "off"}, "security"),
    ({"host": "smtp.example.com", "security": "none"}, "only allowed for this machine"),
    ({"from": "not-an-address"}, "from"),
    ({"from": "a@example.com\r\nBcc: x@example.com"}, "from"),
    ({"to": []}, "to"),
    ({"to": ["a@example.com,b@example.com"]}, "to"),
    ({"to": [f"u{i}@example.com" for i in range(21)]}, "to"),
    ({"include_sample_floors": "yes"}, "include_sample_floors"),
])
def test_bad_settings_name_the_field(tmp_path, changes, word):
    with pytest.raises(ConfigError, match=word):
        load_config(_settings(tmp_path, **changes))


@pytest.mark.parametrize("password", [None, "", "รหัสผ่าน"])
def test_a_user_name_needs_a_usable_password(tmp_path, password):
    with pytest.raises(ConfigError, match="password_file"):
        load_config(_settings(tmp_path, password=password))


def test_errors_never_quote_values(tmp_path):
    path = _settings(tmp_path, port="hunter2")
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert "hunter2" not in str(caught.value) and SECRET not in str(caught.value)
    path.write_text("{broken " + SECRET, encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert SECRET not in str(caught.value)


# ── delivery ────────────────────────────────────────────────────────────────

def _port(server) -> int:
    return server.server_address[1]


def test_deliver_logs_in_and_sends(tmp_path, smtp):
    config = load_config(_settings(tmp_path, port=_port(smtp), to=["it@example.com", "o@example.com"]))
    message = compose(config, [{"kind": "incident_opened", "root": "sw-core",
                                "affected": ["sw-core", "pc-1"], "summary": "down",
                                "ts": "2026-12-01T07:00:00+00:00"}])
    assert deliver(config, message) == ""
    (got,) = smtp.messages
    assert _subject(got) == "[VISSANIX] ล่ม: sw-core (กระทบ 2 อุปกรณ์)"
    assert "sw-core, pc-1" in _text(got)
    assert sum(c.startswith("rcpt") or c.startswith("RCPT") for c in smtp.commands) == 2


def test_wrong_password(tmp_path, smtp, caplog):
    config = load_config(_settings(tmp_path, port=_port(smtp), password="wrong-pass"))
    assert deliver(config, mail._message(config, "x", "y")) == "auth_failed"
    assert not smtp.messages
    assert "wrong-pass" not in caplog.text


def test_all_recipients_refused(smtp):
    config = _config(port=_port(smtp), recipients=("nobody@example.com",))
    assert deliver(config, mail._message(config, "x", "y")) == "refused"


def test_starttls_is_never_skipped(smtp):
    config = _config(port=_port(smtp), security="starttls", username="u", password=SECRET)
    assert deliver(config, mail._message(config, "x", "y")) == "not_supported"
    assert not any(c.upper().startswith("AUTH") for c in smtp.commands)
    assert not smtp.messages


def test_tls_to_a_plain_server_fails(smtp):
    config = _config(port=_port(smtp), security="ssl")
    assert deliver(config, mail._message(config, "x", "y")) == "tls_failed"


def test_nobody_listening():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
    config = _config(port=free)
    assert deliver(config, mail._message(config, "x", "y")) == "connect_failed"


# ── the message ─────────────────────────────────────────────────────────────

def test_several_alerts_share_one_message():
    items = [{"kind": "incident_opened", "root": f"d{i}", "affected": [f"d{i}"], "ts": "x"}
             for i in range(2)]
    items.append({"kind": "incident_closed", "root": "d9", "affected": ["d9"], "ts": "x",
                  "note": "ปิดโดยผู้ใช้ somchai"})
    message = compose(_config(language="en"), items, waiting=4)
    assert _subject(message) == "[VISSANIX] 3 alerts (2 new, 1 closed)"
    body = message.get_content()
    assert "ปิดโดยผู้ใช้ somchai" in body and "4 more alert(s)" in body


def test_long_device_lists_are_cut():
    devices = [f"pc-{i}" for i in range(30)]
    body = compose(_config(language="en"), [
        {"kind": "incident_closed", "root": "pc-0", "affected": devices, "ts": "x"}]).get_content()
    assert "(30)" in body and "+10" in body and "pc-25" not in body
    assert "Devices are back" in body


def test_device_names_cannot_add_headers():
    message = compose(_config(), [{"kind": "incident_opened", "ts": "x",
                                   "root": "a\r\nBcc: thief@example.com", "affected": ["a"]}])
    assert message["Bcc"] is None
    assert "\n" not in message["Subject"]


# ── collecting and sending ──────────────────────────────────────────────────

class _Sender:
    def __init__(self, *results: str) -> None:
        self.results = list(results)
        self.messages = []

    def __call__(self, config, message) -> str:
        self.messages.append(message)
        return self.results.pop(0) if self.results else ""


class _Clock:
    def __init__(self) -> None:
        self.ahead = mail.SETTLE_SEC + 1

    def __call__(self) -> float:
        return time.time() + self.ahead


def _notifier(tmp_path, store=None, sender=None, own=("sw-core", "pc-1"), **settings):
    _settings(tmp_path, **settings)
    store = store or _LabStore()
    sender = sender or _Sender()
    clock = _Clock()
    notifier = EmailNotifier(Bus(), store, tmp_path / "email.json",
                             own_devices=lambda: set(own), send=sender, clock=clock)
    return notifier, store, sender, clock


def _opened(*devices: str) -> dict:
    return {"incident_id": "n/a", "root_device": devices[0], "affected": list(devices),
            "summary": "down", "ts": "2026-12-01T07:00:00+00:00"}


def _make_due(store: _LabStore) -> None:
    for row in store._outbox.values():
        row["next_retry"] -= timedelta(hours=1)


def test_nothing_is_queued_until_there_are_settings(tmp_path):
    store = _LabStore()
    notifier = EmailNotifier(Bus(), store, tmp_path / "email.json")
    assert notifier.accept("incident_opened", _opened("sw-core")) is False
    assert store.outbox_pending("email") == 0
    assert notifier.status()["configured"] is False and notifier.status()["problem"] == ""


def test_only_opening_and_closing_are_mailed(tmp_path):
    notifier, store, _, _ = _notifier(tmp_path)
    assert notifier.accept("incident_updated", _opened("sw-core")) is False
    assert notifier.accept("status_changed", {"device_id": "sw-core"}) is False
    merged = {**_opened("sw-core"), "reason": "superseded by room r1 incident"}
    assert notifier.accept("incident_closed", merged) is False
    assert store.outbox_pending("email") == 0


def test_sample_floors_are_not_mailed_by_default(tmp_path):
    notifier, store, _, _ = _notifier(tmp_path)
    assert notifier.accept("incident_opened", _opened("lab-switch")) is False
    assert notifier.accept("incident_opened", _opened("lab-switch", "pc-1")) is True
    _settings(tmp_path, include_sample_floors=True)         # no restart needed
    assert notifier.accept("incident_opened", _opened("lab-switch")) is True
    assert store.outbox_pending("email") == 2


def test_a_close_event_is_filled_in_from_the_store(tmp_path):
    notifier, store, sender, _ = _notifier(tmp_path)
    incident = store.open_incident("pc-1 down", ["pc-1"], root_device_id="pc-1")
    assert notifier.accept("incident_closed", {"incident_id": str(incident), "ts": "x"}) is True
    assert notifier.flush_once() is True
    assert "pc-1" in _subject(sender.messages[0])


def test_waits_a_moment_then_sends_one_batch(tmp_path):
    notifier, store, sender, clock = _notifier(tmp_path)
    notifier.accept("incident_opened", _opened("sw-core"))
    notifier.accept("incident_opened", _opened("pc-1"))
    clock.ahead = 0
    assert notifier.flush_once() is False                    # still settling
    clock.ahead = mail.SETTLE_SEC + 1
    assert notifier.flush_once() is True
    assert len(sender.messages) == 1
    assert store.outbox_pending("email") == 0 and notifier.status()["last_sent"]


def test_at_most_one_message_per_interval(tmp_path):
    notifier, _, sender, clock = _notifier(tmp_path)
    notifier.accept("incident_opened", _opened("sw-core"))
    assert notifier.flush_once()
    notifier.accept("incident_opened", _opened("pc-1"))
    clock.ahead += mail.MIN_INTERVAL_SEC - 5
    assert notifier.flush_once() is False
    assert notifier.status()["pending"] == 1
    clock.ahead += 10
    assert notifier.flush_once() is True
    assert len(sender.messages) == 2


def test_a_failed_send_is_kept_and_retried_later(tmp_path):
    notifier, store, sender, clock = _notifier(tmp_path, sender=_Sender("connect_failed"))
    notifier.accept("incident_opened", _opened("sw-core"))
    assert notifier.flush_once() is False
    assert notifier.status()["last_error"] == "connect_failed"
    assert store.outbox_pending("email") == 1 and store.outbox_due("email") == []
    (row,) = store._outbox.values()
    assert row["attempts"] == 1
    clock.ahead += mail.MIN_INTERVAL_SEC + 1
    assert notifier.flush_once() is False                    # its retry time not reached
    assert len(sender.messages) == 1
    _make_due(store)
    clock.ahead += mail.MIN_INTERVAL_SEC + 1
    assert notifier.flush_once() is True
    assert notifier.status()["last_error"] == ""


def test_a_bad_password_pauses_sending_until_the_settings_change(tmp_path):
    notifier, _, sender, clock = _notifier(tmp_path, sender=_Sender("auth_failed"))
    notifier.accept("incident_opened", _opened("sw-core"))
    notifier.flush_once()
    notifier.accept("incident_opened", _opened("pc-1"))       # new row, due at once
    clock.ahead += mail.MIN_INTERVAL_SEC + 1
    assert notifier.flush_once() is False
    assert len(sender.messages) == 1
    (tmp_path / "email_password.txt").write_text("fixed-pass", encoding="utf-8")
    assert notifier.flush_once() is True


def test_very_old_alerts_are_dropped(tmp_path):
    notifier, store, sender, _ = _notifier(tmp_path)
    notifier.accept("incident_opened", _opened("sw-core"))
    for row in store._outbox.values():
        row["created_at"] -= timedelta(days=3)
    assert notifier.flush_once() is False
    assert not sender.messages and store.outbox_pending("email") == 0


def test_a_sent_alert_is_not_sent_twice_when_marking_fails(tmp_path):
    class _Flaky(_LabStore):
        broken = True

        def outbox_mark_sent(self, ids):
            if self.broken:
                raise RuntimeError("database gone")
            super().outbox_mark_sent(ids)

    notifier, store, sender, clock = _notifier(tmp_path, store=_Flaky())
    notifier.accept("incident_opened", _opened("sw-core"))
    with pytest.raises(RuntimeError):
        notifier.flush_once()
    store.broken = False
    clock.ahead += mail.MIN_INTERVAL_SEC + 1
    assert notifier.flush_once() is False
    assert len(sender.messages) == 1 and store.outbox_pending("email") == 0


def test_test_message_and_its_limits(tmp_path):
    notifier, _, sender, clock = _notifier(tmp_path, sender=_Sender("auth_failed"))
    assert notifier.send_test() == "auth_failed"
    assert notifier.send_test() == "too_soon"
    clock.ahead += mail.TEST_INTERVAL_SEC + 1
    assert notifier.send_test() == ""
    assert "ทดสอบ" in _subject(sender.messages[-1])
    (tmp_path / "email.json").write_text("nope", encoding="utf-8")
    assert notifier.send_test() == "config_invalid"
    (tmp_path / "email.json").unlink()
    assert notifier.send_test() == "not_configured"


def test_status_shows_no_secrets_or_addresses(tmp_path):
    notifier, *_ = _notifier(tmp_path)
    shown = json.dumps(notifier.status())
    assert notifier.status()["recipients"] == 1
    assert SECRET not in shown and "example.com" not in shown


def test_from_the_bus_to_a_mailbox(tmp_path, smtp, monkeypatch):
    monkeypatch.setattr(mail, "SETTLE_SEC", 0.0)
    monkeypatch.setattr(mail, "POLL_SEC", 0.02)

    async def scenario():
        bus = Bus()
        notifier = EmailNotifier(bus, _LabStore(), _settings(tmp_path, port=_port(smtp)),
                                 own_devices=lambda: {"pc-1"})
        notifier.start()
        await bus.publish(Event("status_changed", {"device_id": "pc-1"}))
        await bus.publish(Event("incident_opened", _opened("pc-1")))
        for _ in range(200):
            if smtp.messages:
                break
            await asyncio.sleep(0.02)
        await notifier.stop()
        assert bus._subscribers == []

    asyncio.run(scenario())
    assert len(smtp.messages) == 1


def test_default_settings_path(monkeypatch, tmp_path):
    monkeypatch.delenv("FM_EMAIL_CONFIG", raising=False)
    assert mail.config_path().parts[-3:] == ("data", "notify", "email.json")
    monkeypatch.setenv("FM_EMAIL_CONFIG", str(tmp_path / "x.json"))
    assert mail.config_path() == tmp_path / "x.json"


# ── API ─────────────────────────────────────────────────────────────────────

def _client(notifier=None, verifier=None) -> TestClient:
    app = create_app(store=_LabStore(), floor_data={}, verifier=verifier or _StubVerifier(),
                     allowed_origins=frozenset({ORIGIN}), monitoring=True)
    if notifier is not None:
        app.state.mailer = notifier
    return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000))


def _post_test(client, origin=ORIGIN):
    return client.post("/api/v1/notifications/email/test", json={},
                       headers={"origin": origin} if origin else {})


def test_api_shows_email_state(tmp_path):
    notifier, *_ = _notifier(tmp_path)
    data = _client(notifier).get("/api/v1/notifications").json()["data"]
    assert data["email"]["configured"] is True
    assert SECRET not in json.dumps(data)
    assert _client().get("/api/v1/notifications").json()["data"]["email"]["configured"] is False


def test_api_sends_a_test_message(tmp_path):
    notifier, _, sender, _ = _notifier(tmp_path)
    assert _post_test(_client(notifier)).json()["data"] == {"sent": True, "error": ""}
    assert len(sender.messages) == 1
    assert _post_test(_client(notifier)).json()["data"] == {"sent": False, "error": "too_soon"}
    assert _post_test(_client()).status_code == 409


@pytest.mark.parametrize("origin", [None, "http://evil.example"])
def test_api_test_message_needs_an_allowed_origin(tmp_path, origin):
    notifier, _, sender, _ = _notifier(tmp_path)
    assert _post_test(_client(notifier), origin).status_code == 403
    assert not sender.messages


def test_api_test_message_needs_a_signed_in_user(tmp_path):
    notifier, _, sender, _ = _notifier(tmp_path)
    assert _post_test(_client(notifier, verifier=_NullVerifier())).status_code == 403
    assert not sender.messages
