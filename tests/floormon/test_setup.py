"""
tests/floormon/test_setup.py
----------------------------
T-20: the first-run token that makes the first owner, and versioned configuration with rollback.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_setup.py -q
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from floormon.accounts import passwords
from floormon.accounts.repo import MemoryRepo as AccountRepo
from floormon.accounts.service import AccountService
from floormon.executor import channel
from floormon.server.app import create_app
from floormon.server.run import _LabStore
from floormon.setup import cli
from floormon.setup.bootstrap import LIFE, TRIES, Bootstrap, SetupError
from floormon.setup.config_store import KEEP, ConfigError, ConfigStore

NOW = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)
OWNER_PW = "first-owner-pass-phrase-81"
ORIGIN = "http://127.0.0.1:8765"


@pytest.fixture(autouse=True)
def _quick_hashes(monkeypatch):
    monkeypatch.setattr(passwords, "SCRYPT_N", 2 ** 4)
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


def fresh(tmp_path, clock=None, **kw):
    accounts = AccountService(AccountRepo(), now=lambda: NOW)
    return Bootstrap(accounts, tmp_path / "setup", clock=clock or Clock(), **kw), accounts


def token_of(boot):
    return json.loads(boot.path.read_text(encoding="utf-8"))["token"]


# ── the bootstrap token ─────────────────────────────────────────────────────

def test_the_token_file_is_private_and_the_command_never_prints_the_token(tmp_path, capsys):
    boot, _ = fresh(tmp_path)
    lines = []
    assert cli.run(["new-token"], boot, lines.append) == 0
    token = token_of(boot)
    assert str(boot.path) in lines[0] and all(token not in line for line in lines)
    assert token not in capsys.readouterr().out
    if os.name == "nt":
        assert channel.exposed_to(boot.path) == []                         # no broad group can read it
    else:
        assert (boot.path.stat().st_mode & 0o777) == 0o600


def test_a_token_that_cannot_be_protected_is_not_kept(tmp_path):
    def broken(path):
        raise SetupError("cannot_protect_token", 500)
    boot, _ = fresh(tmp_path, protect=broken)
    with pytest.raises(SetupError):
        boot.issue()
    assert not boot.path.exists() and not list((tmp_path / "setup").glob("*"))


def test_a_right_token_makes_the_owner_once_and_the_file_goes(tmp_path):
    boot, accounts = fresh(tmp_path)
    boot.issue()
    token = token_of(boot)
    made = boot.claim(token, "chief", "The Chief", OWNER_PW)
    assert made["username"] == "chief" and made["role"] == "owner"
    accounts.login("chief", OWNER_PW)
    assert not boot.path.exists()
    for again in (token, "x" * 43):
        with pytest.raises(SetupError) as err:
            boot.claim(again, "other", "Other", OWNER_PW)
        assert err.value.code == "owner_exists" and err.value.status == 409
    with pytest.raises(SetupError) as err:
        boot.issue()
    assert err.value.code == "owner_exists"


def test_wrong_missing_and_old_tokens_get_the_same_refusal(tmp_path):
    clock = Clock()
    boot, _ = fresh(tmp_path, clock)
    with pytest.raises(SetupError) as missing:
        boot.claim("a" * 43, "chief", "Chief", OWNER_PW)                    # no token was ever made
    boot.issue()
    token = token_of(boot)
    with pytest.raises(SetupError) as wrong:
        boot.claim("b" * 43, "chief", "Chief", OWNER_PW)
    with pytest.raises(SetupError) as short:
        boot.claim("abc", "chief", "Chief", OWNER_PW)
    clock.now += LIFE + timedelta(seconds=1)
    with pytest.raises(SetupError) as old:
        boot.claim(token, "chief", "Chief", OWNER_PW)
    assert {e.value.code for e in (missing, wrong, short, old)} == {"bad_token"}
    assert {e.value.status for e in (missing, wrong, short, old)} == {403}


def test_five_wrong_tries_lock_it_even_for_the_right_token_until_the_lock_ends(tmp_path):
    clock = Clock()
    boot, _ = fresh(tmp_path, clock)
    boot.issue()
    token = token_of(boot)
    for _ in range(TRIES):
        with pytest.raises(SetupError):
            boot.claim("z" * 43, "chief", "Chief", OWNER_PW)
    with pytest.raises(SetupError) as err:
        boot.claim(token, "chief", "Chief", OWNER_PW)
    assert err.value.code == "too_many_tries" and err.value.status == 429
    clock.now += timedelta(minutes=16)
    assert boot.claim(token, "chief", "Chief", OWNER_PW)["username"] == "chief"


def test_a_weak_password_does_not_burn_the_token(tmp_path):
    boot, _ = fresh(tmp_path)
    boot.issue()
    token = token_of(boot)
    with pytest.raises(SetupError):
        boot.claim(token, "chief", "Chief", "short")
    assert boot.path.exists()
    assert boot.claim(token, "chief", "Chief", OWNER_PW)["username"] == "chief"


def test_a_new_token_replaces_the_old_one(tmp_path):
    boot, _ = fresh(tmp_path)
    boot.issue()
    first = token_of(boot)
    boot.issue()
    assert token_of(boot) != first
    with pytest.raises(SetupError):
        boot.claim(first, "chief", "Chief", OWNER_PW)


# ── versioned configuration ─────────────────────────────────────────────────

def check_notify(data):
    if data.get("port", 25) not in range(1, 65536):
        raise ValueError("port out of range")
    return {k: data[k] for k in sorted(data)}


def store(tmp_path, **kw):
    s = ConfigStore(tmp_path / "config", **kw)
    s.register("notify", check_notify)
    return s


def test_every_change_is_a_new_version_and_nothing_is_written_when_nothing_changed(tmp_path):
    s = store(tmp_path)
    assert s.get("notify") is None
    assert s.put("notify", {"host": "mail.lan", "port": 25}, "ada", "first") == 1
    assert s.put("notify", {"host": "mail.lan", "port": 25}, "ada") is None
    assert s.put("notify", {"host": "mail.lan", "port": 587}, "sam", "tls") == 2
    assert s.get("notify") == {"host": "mail.lan", "port": 587}
    rows = s.history("notify")
    assert [r["version"] for r in rows] == [2, 1] and rows[0]["by"] == "sam" and rows[1]["note"] == "first"
    assert s.diff("notify", 1, 2) == {"added": {}, "removed": {}, "changed": {"port": {"from": 25, "to": 587}}}


def test_rollback_makes_a_new_version_with_all_the_old_values(tmp_path):
    audit = []
    s = store(tmp_path, audit=lambda event, **f: audit.append((event, f)))
    s.put("notify", {"host": "mail.lan", "port": 25, "from": "it@x.lan", "nested": {"a": 1, "b": [1, 2]}}, "ada")
    s.put("notify", {"host": "other", "port": 465}, "sam")
    assert s.rollback("notify", 1, "boss") == 3
    assert s.get("notify") == {"host": "mail.lan", "port": 25, "from": "it@x.lan", "nested": {"a": 1, "b": [1, 2]}}
    assert [r["version"] for r in s.history("notify")] == [3, 2, 1] and s.history("notify")[0]["from"] == 1
    assert s.rollback("notify", 1, "boss") is None                               # already current
    assert [e for e, _ in audit] == ["config_put", "config_put", "config_rollback"]
    assert audit[-1][1]["restored"] == 1 and audit[-1][1]["by"] == "boss"


def test_secrets_bad_values_and_unknown_names_are_refused(tmp_path):
    s = store(tmp_path)
    for bad in ({"smtp_password": "x"}, {"nested": {"api_key": "x"}}, {"auth_token": "x"}):
        with pytest.raises(ConfigError) as err:
            s.put("notify", bad, "ada")
        assert err.value.code == "secret_in_config"
    with pytest.raises(ConfigError) as err:
        s.put("notify", {"port": 99999}, "ada")
    assert err.value.code.startswith("refused:")
    for bad_name in ("nope", "../etc", "Notify", "", None):
        with pytest.raises(ConfigError):
            s.get(bad_name)
    with pytest.raises(ConfigError):
        s.put("notify", ["not", "a", "dict"], "ada")
    with pytest.raises(ConfigError) as err:
        s.rollback("notify", 7, "ada")
    assert err.value.code == "unknown_version"
    assert s.get("notify") is None


def test_rollback_still_has_to_pass_todays_check(tmp_path):
    s = store(tmp_path)
    s.put("notify", {"port": 25}, "ada")
    s.put("notify", {"port": 587}, "ada")
    s._checks["notify"] = lambda data: (_ for _ in ()).throw(ValueError("old values no longer allowed"))
    with pytest.raises(ConfigError):
        s.rollback("notify", 1, "ada")
    assert s.get("notify") == {"port": 587}


def test_only_the_newest_versions_are_kept_and_no_staging_files_are_left(tmp_path):
    s = store(tmp_path)
    for i in range(KEEP + 5):
        s.put("notify", {"port": 1000 + i}, "ada")
    versions = [r["version"] for r in s.history("notify")]
    assert len(versions) == KEEP and versions[0] == KEEP + 5
    assert not list((tmp_path / "config" / "notify").glob("*.new"))


# ── through the whole app ───────────────────────────────────────────────────

def build_app(tmp_path):
    accounts = AccountService(AccountRepo(), now=lambda: datetime.now(timezone.utc))
    app = create_app(store=_LabStore(), floor_data={}, accounts=accounts, monitoring=True, public_base_url=ORIGIN,
                     allowed_origins=frozenset({ORIGIN}), setup_dir=tmp_path / "setup")
    app.state.config.register("notify", check_notify)
    return app, accounts


def client(app, host="127.0.0.1"):
    return TestClient(app, base_url=ORIGIN, client=(host, 50000), headers={"origin": ORIGIN})


def test_first_run_through_the_page_then_the_page_closes(tmp_path):
    app, accounts = build_app(tmp_path)
    browser = client(app)
    assert browser.get("/api/v1/setup/state").json()["data"] == {"needs_owner": True}
    app.state.bootstrap.issue()
    token = token_of(app.state.bootstrap)
    assert browser.post("/api/v1/setup/claim", json={"token": "n" * 43, "username": "chief", "name": "Chief", "password": OWNER_PW}).status_code == 403
    made = browser.post("/api/v1/setup/claim", json={"token": token, "username": "chief", "name": "Chief", "password": OWNER_PW})
    assert made.status_code == 201 and made.json()["data"] == {"username": "chief"}
    assert OWNER_PW not in made.text and token not in made.text
    assert browser.get("/api/v1/setup/state").json()["data"] == {"needs_owner": False}
    again = browser.post("/api/v1/setup/claim", json={"token": token, "username": "x1", "name": "X", "password": OWNER_PW})
    assert again.status_code == 409
    accounts.login("chief", OWNER_PW)


def test_first_run_routes_take_only_a_browser_on_this_computer(tmp_path):
    app, _ = build_app(tmp_path)
    app.state.bootstrap.issue()
    token = token_of(app.state.bootstrap)
    body = {"token": token, "username": "chief", "name": "Chief", "password": OWNER_PW}
    assert client(app, "192.168.1.50").get("/api/v1/setup/state").status_code == 403           # another computer
    assert client(app, "192.168.1.50").post("/api/v1/setup/claim", json=body).status_code == 403
    no_origin = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000))
    assert no_origin.post("/api/v1/setup/claim", json=body).status_code == 403
    assert client(app).get("/api/v1/setup/state", headers={"x-forwarded-for": "8.8.8.8"}).status_code == 403   # behind a proxy
    assert app.state.bootstrap.needs_owner()


def test_config_routes_need_a_role_and_rollback_needs_an_administrator(tmp_path):
    app, accounts = build_app(tmp_path)
    boss = accounts.create_first_owner("boss", "Boss", OWNER_PW)
    for name, role in (("ada", "it_admin"), ("sam", "it_staff"), ("mint", "dept_member")):
        accounts.create_user(boss, username=name, name=name.title(), role=role, dept="it", password=f"staff-phrase-82x-{len(name)}")
        accounts.repo.update_user(name, must_change=False)
    app.state.config.put("notify", {"port": 25}, "ada", "one")
    app.state.config.put("notify", {"port": 587}, "ada", "two")

    def signed(name):
        c = client(app)
        assert c.post("/api/v1/auth/login", json={"username": name, "password": f"staff-phrase-82x-{len(name)}"}).status_code == 200
        return c

    assert client(app).get("/api/v1/config").status_code in (401, 403)
    assert signed("mint").get("/api/v1/config").status_code == 403
    staff, admin = signed("sam"), signed("ada")
    assert staff.get("/api/v1/config").json()["data"] == {"names": ["notify"]}
    history = staff.get("/api/v1/config/notify/history").json()["data"]["versions"]
    assert [v["version"] for v in history] == [2, 1]
    assert staff.get("/api/v1/config/notify/diff?a=1&b=2").json()["data"]["changed"] == {"port": {"from": 25, "to": 587}}
    assert staff.post("/api/v1/config/notify/rollback", json={"version": 1}).status_code == 403
    assert admin.post("/api/v1/config/notify/rollback", json={"version": "1"}).status_code == 400
    assert admin.post("/api/v1/config/notify/rollback", json={"version": 9}).status_code == 404
    assert admin.get("/api/v1/config/nope/history").status_code == 404
    done = admin.post("/api/v1/config/notify/rollback", json={"version": 1})
    assert done.status_code == 200 and done.json()["data"] == {"version": 3, "changed": True}
    assert app.state.config.get("notify") == {"port": 25}
