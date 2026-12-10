"""
tests/floormon/test_setup_page.py
---------------------------------
The Setup Wizard: each step is looked up in the running system, never assumed.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_setup_page.py -q
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from floormon.accounts import passwords
from floormon.accounts.repo import MemoryRepo
from floormon.accounts.service import AccountService
from floormon.server import auth
from floormon.server.app import create_app
from floormon.server.run import _LabStore

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://127.0.0.1:8765"
PATH = "/api/v1/setup"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("FM_SECRETS_DIR", str(tmp_path / "keys-dir"))
    monkeypatch.setenv("FM_GOOGLE_CLIENT_FILE", str(tmp_path / "no-google.json"))
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)
    saved = auth._CURRENT_VERIFIER
    yield
    auth.inject_verifier(saved)


class Site:
    def __init__(self):
        self.accounts = AccountService(MemoryRepo())
        self.boss = self.accounts.create_first_owner("boss", "Boss", "owner-test-pass-71")
        self.add("sam", "it_staff")
        self.app = create_app(store=_LabStore(), floor_data={"rooms": [], "devices": [], "links": []},
                              accounts=self.accounts, monitoring=True, public_base_url=ORIGIN,
                              allowed_origins=frozenset({ORIGIN}))

    def add(self, name, role):
        self.accounts.create_user(self.boss, username=name, name=name.title(), role=role, dept="it",
                                  password="staff-test-pass-54")
        self.accounts.repo.update_user(name, must_change=False)

    def signed(self, name):
        client = TestClient(self.app, base_url=ORIGIN, client=("127.0.0.1", 50000), headers={"origin": ORIGIN})
        password = "owner-test-pass-71" if name == "boss" else "staff-test-pass-54"
        assert client.post("/api/v1/auth/login",
                           json={"username": name, "password": password}).status_code == 200
        return client

    def steps(self):
        reply = self.signed("sam").get(PATH)
        assert reply.status_code == 200, reply.text
        return {s["id"]: s for s in reply.json()["data"]["steps"]}


def test_a_new_system():
    found = Site().steps()
    assert found["database"]["done"] is True
    for name in ("floor", "monitoring", "staff", "staff_door", "alerts", "watch", "second_approver", "ai",
                 "knowledge", "ranges", "computers", "digest"):
        assert found[name]["done"] is False, name


def test_steps_turn_done_when_they_are():
    site = Site()
    site.add("mint", "dept_member")
    site.add("ada", "it_admin")
    state = site.app.state
    guide = state.knowledge.listed()["guides"][0]
    state.knowledge.review("boss", guide["id"], guide["edited_at"])
    state.watch.add({"kind": "date", "name": "licence", "expires": "2027-01-01"})
    state.ip_plan.save(state.ip_plan.get()["rev"], {"networks": [{"name": "lan", "cidr": "192.168.1.0/24"}], "ranges": [{"from": "192.168.1.1", "to": "192.168.1.254"}]})
    state.insight.change(True, 8)
    row, code = state.remote.add_computer("boss", "pc")
    state.remote.enroll(code, "pc")
    state.assets._rows = lambda: []
    found = site.steps()
    for name in ("staff", "second_approver", "knowledge", "watch", "ranges", "digest", "computers"):
        assert found[name]["done"] is True, name
    assert found["floor"]["done"] is False


def test_what_cannot_be_looked_up_is_not_called_done():
    site = Site()
    site.app.state.watch = None
    site.app.state.insight = None
    found = site.steps()
    assert found["watch"]["done"] is None and found["digest"]["done"] is None
    assert found["database"]["done"] is True


def test_every_step_has_words_and_a_real_page():
    found = Site().steps()
    page = (ROOT / "floormon" / "viewer" / "app.html").read_text(encoding="utf-8")
    for name in ("th", "en"):
        words = json.loads((ROOT / "floormon" / "viewer" / "i18n" / f"{name}.json").read_text(encoding="utf-8"))
        for step in found:
            assert words[f"setup.s_{step}"] and words[f"setup.how_{step}"], step
    for step in found.values():
        assert not step["view"] or f'id="{step["view"]}"' in page, step["view"]


def test_who_and_from_where():
    site = Site()
    site.add("mint", "dept_member")
    anyone = TestClient(site.app, base_url=ORIGIN, client=("127.0.0.1", 1))
    for client in (site.signed("mint"), anyone):
        assert client.get(PATH).status_code in (401, 403)
    assert site.signed("boss").get(PATH, headers={"x-forwarded-for": "1.2.3.4"}).status_code == 403
