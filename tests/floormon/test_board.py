"""
tests/floormon/test_board.py
----------------------------
Announcements and self-help guides on the staff page: what IT writes, what staff
get, and what they never get.  No port is opened.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_board.py -q
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from floormon.accounts import passwords
from floormon.accounts.repo import MemoryRepo
from floormon.accounts.service import AccountService
from floormon.kb.book import KnowledgeBook
from floormon.lan import app as lan_app
from floormon.lan.board import Board, BoardError
from floormon.lan.parts import PARTS, chosen
from floormon.server import auth
from floormon.server.app import create_app
from floormon.server.run import _LabStore

ORIGIN = "http://127.0.0.1:8765"
DOOR = "https://192.168.1.10:8443"
NOW = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("FM_SECRETS_DIR", str(tmp_path / "keys-dir"))
    monkeypatch.setenv("FM_GOOGLE_CLIENT_FILE", str(tmp_path / "no-google.json"))
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)
    saved = auth._CURRENT_VERIFIER
    yield
    auth.inject_verifier(saved)


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


def refused(call, *args) -> str:
    with pytest.raises(BoardError) as caught:
        call(*args)
    return caught.value.code


# ── the board ───────────────────────────────────────────────────────────────

def test_posted_shown_and_gone_in_time():
    clock = Clock()
    board = Board(None, clock=clock)
    board.post("sam", "บอกให้ทราบ", "info", 4)
    board.post("sam", " เน็ตบัญชีล่ม\nกำลังแก้ ", "problem", 24)
    seen = board.current()
    assert [r["level"] for r in seen] == ["problem", "info"]            # faults first
    assert seen[0]["text"] == "เน็ตบัญชีล่ม\nกำลังแก้" and "by" not in seen[0]
    clock.now += timedelta(hours=5)
    assert [r["level"] for r in board.current()] == ["problem"]
    clock.now += timedelta(hours=24)
    assert board.current() == [] and [r["live"] for r in board.listed()] == [False, False]


def test_taken_down():
    board = Board(None, clock=Clock())
    number = board.post("sam", "x", "info", 4)
    board.end(number)
    assert board.current() == [] and board.listed()[0]["ended_at"]
    assert refused(board.end, number) == "not_found"
    assert refused(board.end, 99) == "not_found"


@pytest.mark.parametrize("text, level, hours, code", [
    ("", "info", 4, "text_required"), ("  \n ", "info", 4, "text_required"), (5, "info", 4, "bad_request"),
    ("x" * 301, "info", 4, "too_long"), ("x", "loud", 4, "bad_request"), ("x", "info", 0, "bad_request"),
    ("x", "info", 169, "bad_request"), ("x", "info", "4", "bad_request"), ("x", "info", True, "bad_request")])
def test_bad_announcements(text, level, hours, code):
    board = Board(None)
    assert refused(board.post, "sam", text, level, hours) == code
    assert board.listed() == []


def test_five_at_once():
    board = Board(None, clock=Clock())
    numbers = [board.post("sam", str(n), "info", 4) for n in range(5)]
    assert refused(board.post, "sam", "six", "info", 4) == "too_many"
    board.end(numbers[0])
    assert board.post("sam", "six", "info", 4) == 6


def test_kept_damaged_and_unsaved(tmp_path):
    path = tmp_path / "b" / "board.json"
    board = Board(path, clock=Clock())
    board.post("sam", "x", "info", 4)
    assert [r["text"] for r in Board(path, clock=Clock()).current()] == ["x"]
    for content in ("no", "[]", '{"items": [{"id": "1"}], "next": 2}', '{"items": 4}'):
        path.write_text(content)
        assert Board(path).listed() == []
        assert path.with_name("board.json.unreadable").read_text() == content
    (tmp_path / "file").write_text("x")
    broken = Board(tmp_path / "file" / "board.json")
    assert refused(broken.post, "sam", "x", "info", 4) == "cannot_save"
    assert broken.current() == []


# ── the parts ───────────────────────────────────────────────────────────────

def test_guides_wait_for_it_to_turn_them_on():
    assert chosen({}) == {"report": True, "mine": True, "answers": True, "news": True, "guides": False,
                          "tech": False, "files": False}
    assert chosen(None) == chosen({}) and chosen({"guides": "yes"})["guides"] is False
    assert chosen({"guides": True, "news": False}) == {**chosen({}), "guides": True, "news": False}
    assert set(chosen({"other": True})) == set(PARTS)


def test_settings_saved_before_these_parts_existed(tmp_path):
    from floormon.lan.control import Controller
    (tmp_path / "settings.json").write_text(json.dumps(
        {"enabled": False, "address": "", "port": 8443,
         "parts": {"report": False, "mine": True, "answers": True}}))
    kept = Controller(folder=tmp_path, publish=tmp_path / "ca", kit=tmp_path / "kit",
                      make_app=lambda url, parts: None).parts()
    assert kept == {"report": False, "mine": True, "answers": True, "news": True, "guides": False,
                    "tech": False, "files": False}          # staff files stay off until IT chooses them


# ── at the staff door ───────────────────────────────────────────────────────

class Door:
    def __init__(self, parts=None, board=True):
        self.accounts = AccountService(MemoryRepo())
        boss = self.accounts.create_first_owner("boss", "Boss", "owner-test-pass-71")
        self.accounts.create_user(boss, username="mint", name="Mint", role="dept_member", dept="it",
                                  password="staff-test-pass-54")
        self.accounts.repo.update_user("mint", must_change=False)
        from floormon.server.work_api import build_service
        self.work = build_service(_LabStore(), {}, None, self.accounts)
        self.book = self.work.knowledge = KnowledgeBook(None)
        self.board = Board(None) if board else None
        self.parts = parts if parts is not None else chosen({"guides": True})
        self.app = lan_app.create_lan_app(repo=self.accounts.repo, work=self.work, base_url=DOOR,
                                          parts=lambda: self.parts, board=self.board)

    def client(self, sign_in=True):
        client = TestClient(self.app, base_url=DOOR, client=("192.168.1.50", 1), headers={"origin": DOOR})
        if sign_in:
            assert client.post("/api/login", json={"username": "mint",
                                                   "password": "staff-test-pass-54"}).status_code == 200
        return client

    def review(self, number):
        guide = next(g for g in self.book.listed()["guides"] if g["id"] == number)
        self.book.review("boss", number, guide["edited_at"])


def test_staff_read_announcements_without_names():
    door = Door()
    door.board.post("sam-AUTHOR-CANARY", "เน็ตล่ม <b>x</b>", "problem", 4)
    reply = door.client().get("/api/news")
    assert reply.status_code == 200 and "AUTHOR-CANARY" not in reply.text
    assert reply.json()["data"]["news"][0]["text"] == "เน็ตล่ม <b>x</b>"


def test_staff_read_only_the_advice_of_reviewed_guides():
    door = Door()
    client = door.client()
    assert client.get("/api/guides").json()["data"]["guides"] == []          # all drafts
    door.review(1)
    door.book.save_guide("sam", {"title": "no advice", "steps": "STEPS-CANARY", "keywords": "KEYWORD-CANARY"})
    door.review(4)
    reply = client.get("/api/guides")
    rows = reply.json()["data"]["guides"]
    assert [r["id"] for r in rows] == [1] and set(rows[0]) == {"id", "title", "advice"}
    first = next(g for g in door.book.listed()["guides"] if g["id"] == 1)
    assert rows[0]["advice"] == first["staff_message"] and first["steps"][:30] not in reply.text
    assert "CANARY" not in reply.text
    door.book.save_guide("sam", {**first, "staff_message": "ใหม่"}, 1)        # a draft again
    assert client.get("/api/guides").json()["data"]["guides"] == []


@pytest.mark.parametrize("part", ["news", "guides"])
def test_a_part_switched_off(part):
    door = Door()
    door.review(1)
    door.board.post("sam", "x", "info", 4)
    client = door.client()
    assert client.get(f"/api/{part}").status_code == 200
    door.parts = {**door.parts, part: False}
    reply = client.get(f"/api/{part}")
    assert reply.status_code == 403 and reply.json()["error"]["code"] == "part_off"
    assert client.get("/api/me").json()["data"]["parts"][part] is False


def test_only_signed_in_staff_with_their_own_password():
    door = Door()
    anyone = door.client(sign_in=False)
    for path in ("/api/news", "/api/guides"):
        assert anyone.get(path).status_code == 401
    client = door.client()
    door.accounts.repo.update_user("mint", must_change=True)
    for path in ("/api/news", "/api/guides"):
        assert client.get(path).json()["error"]["code"] == "must_change"
    for path in ("/api/v1/board", "/api/v1/knowledge", "/api/v1/assets"):
        assert client.get(path).status_code == 404


def test_a_door_without_a_board():
    door = Door(board=False)
    assert door.client().get("/api/news").json()["data"] == {"news": []}


# ── IT's side ───────────────────────────────────────────────────────────────

class Site:
    def __init__(self):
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

    def signed(self, name):
        client = TestClient(self.app, base_url=ORIGIN, client=("127.0.0.1", 50000), headers={"origin": ORIGIN})
        password = "owner-test-pass-71" if name == "boss" else "staff-test-pass-54"
        assert client.post("/api/v1/auth/login",
                           json={"username": name, "password": password}).status_code == 200
        return client


PATH = "/api/v1/board"


def test_it_staff_announce_and_take_down():
    site = Site()
    sam = site.signed("sam")
    first = sam.get(PATH).json()["data"]
    assert first == {"news": [], "door_open": False, "part_on": False}
    made = sam.post(PATH, json={"text": "TEXT-CANARY", "level": "problem", "hours": 4})
    row = made.json()["data"]["news"][0]
    assert row["live"] and row["by"] == "sam"
    assert sam.post(f"{PATH}/{row['id']}/end", json={}).json()["data"]["news"][0]["live"] is False
    assert sam.post(PATH, json={"text": "", "level": "info", "hours": 4}).json()["error"]["code"] == "text_required"
    rows = [r for r in site.store.list_audit(20) if r.action.startswith("board_")]
    assert {r.action for r in rows} == {"board_post", "board_end"}
    assert "TEXT-CANARY" not in json.dumps([r.detail for r in rows])


def test_who_and_from_where():
    site = Site()
    anyone = TestClient(site.app, base_url=ORIGIN, client=("127.0.0.1", 1), headers={"origin": ORIGIN})
    good = {"text": "x", "level": "info", "hours": 4}
    for client in (site.signed("mint"), anyone):
        for reply in (client.get(PATH), client.post(PATH, json=good), client.post(f"{PATH}/1/end", json={})):
            assert reply.status_code in (401, 403)
    sam = site.signed("sam")
    for headers in ({"origin": "https://evil.example"}, {"x-forwarded-for": "1.2.3.4"}):
        assert sam.post(PATH, json=good, headers=headers).status_code == 403
    assert site.app.state.board.listed() == []
