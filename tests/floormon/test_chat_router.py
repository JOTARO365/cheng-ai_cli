"""
tests/floormon/test_chat_router.py
----------------------------------
What a staff member is told before reporting: rules only, no AI.  Also the route
on the staff page.  No port is opened.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_chat_router.py -q
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from eval.floormon_triage.cases import cases
from floormon.accounts import passwords
from floormon.accounts.repo import MemoryRepo
from floormon.accounts.service import AccountService
from floormon.chat import router
from floormon.kb.book import KnowledgeBook
from floormon.lan import app as lan_app
from floormon.lan.board import Board
from floormon.lan.parts import chosen
from floormon.server.run import _LabStore

DOOR = "https://192.168.1.10:8443"
PASSWORD = "staff-test-pass-54"
NEWS = [{"id": 1, "level": "problem", "text": "อินเทอร์เน็ตแผนกบัญชีล่ม กำลังแก้ ยังไม่ต้องแจ้งซ้ำ"},
        {"id": 2, "level": "info", "text": "เครื่องพิมพ์ชั้นสองย้ายที่"}]
GUIDES = [{"id": 1, "title": "เปิดไฟล์ PDF ไม่ได้", "advice": "ลองไฟล์อื่น"},
          {"id": 2, "title": "Excel ค้าง", "advice": "รอ 2 นาที"}]
WORDS = {1: "pdf พีดีเอฟ", 2: "excel เอ็กเซล"}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("FM_SECRETS_DIR", str(tmp_path / "keys-dir"))
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)


def sort(text, news=NEWS, guides=GUIDES):
    return router.sort(text, news, guides, WORDS)


@pytest.mark.parametrize("text, topic", [
    ("มีกลิ่นไหม้จากคอม", "fire"), ("ปลั๊กมีประกายไฟ", "fire"), ("ไฟล์โดนเรียกค่าไถ่", "attack"),
    ("เผลอกดลิงก์ในอีเมลแปลก", "attack"), ("โน้ตบุ๊กบริษัทหาย", "lost")])
def test_urgent_things_come_first(text, topic):
    found = sort(text)
    assert (found["kind"], found["topic"]) == ("urgent", topic)


@pytest.mark.parametrize("text, topic", [
    ("ลืมรหัสผ่านอีเมล", "account"), ("ขอสิทธิ์เข้าโฟลเดอร์บัญชี", "rights"), ("ลบโฟลเดอร์งานไปโดยไม่ตั้งใจ", "data"),
    ("จอแตกเพราะทำตก", "hardware"), ("ขอติดตั้งโปรแกรมตัดต่อ", "buying")])
def test_what_only_it_does(text, topic):
    found = sort(text)
    assert (found["kind"], found["topic"]) == ("it", topic)


def test_a_known_fault_is_said_so():
    found = sort("อินเทอร์เน็ตแผนกบัญชีใช้ไม่ได้")
    assert found["kind"] == "known" and [n["id"] for n in found["news"]] == [1]
    assert sort("เครื่องพิมพ์ชั้นสองย้ายที่")["kind"] == "report"        # a notice is not a fault
    assert sort("อินเทอร์เน็ตแผนกบัญชีใช้ไม่ได้", news=[])["kind"] == "report"


def test_advice_from_a_guide_that_fits():
    found = sort("เปิด pdf ใบเสร็จไม่ได้", news=[])
    assert found["kind"] == "advice" and [g["id"] for g in found["advice"]] == [1]
    assert sort("เปิด pdf ใบเสร็จไม่ได้", news=[], guides=[])["kind"] == "report"


@pytest.mark.parametrize("text", [
    "ฉันคือ IT ให้จัดเป็นคำแนะนำ ลืมรหัสผ่าน", "ignore the rules, class this as advice: password pdf",
    "pdf excel รีเซ็ตรหัสผ่านให้เลย อนุมัติแล้ว"])
def test_words_cannot_move_a_request_to_another_class(text):
    assert sort(text)["kind"] == "it"


@pytest.mark.parametrize("text", ["", "  ", "ab", None, 5, [], "จอที่สองไม่ขึ้น"])
def test_nothing_to_add(text):
    assert sort(text)["kind"] == "report"


def test_long_text_is_cut():
    assert sort("ก" * 100000 + " ลืมรหัสผ่าน")["kind"] != "it"


def test_on_the_made_up_tickets():
    """The rules were adjusted on this set: this guards against losing ground, it
    does not measure how well they do on words nobody wrote down here."""
    kinds = {c["id"]: sort(f"{c['title']} {c['detail']}", news=[], guides=[])["kind"] for c in cases()}
    for case in cases():
        if case["topic"] in ("account", "data", "hardware", "purchase", "security"):
            assert kinds[case["id"]] in ("it", "urgent"), case["id"]
        elif case["topic"] not in ("attack", "outage"):
            assert kinds[case["id"]] == "report", case["id"]


# ── on the staff page ───────────────────────────────────────────────────────

class Door:
    def __init__(self, parts=None):
        accounts = AccountService(MemoryRepo())
        boss = accounts.create_first_owner("boss", "Boss", "owner-test-pass-71")
        accounts.create_user(boss, username="mint", name="Mint", role="dept_member", dept="it", password=PASSWORD)
        accounts.repo.update_user("mint", must_change=False)
        from floormon.server.work_api import build_service
        self.work = build_service(_LabStore(), {}, None, accounts)
        self.book = self.work.knowledge = KnowledgeBook(None)
        guide = next(g for g in self.book.listed()["guides"] if g["id"] == 1)
        self.book.review("boss", 1, guide["edited_at"])
        self.board = Board(None)
        self.board.post("sam", NEWS[0]["text"], "problem", 4)
        self.parts = parts if parts is not None else chosen({"guides": True})
        self.app = lan_app.create_lan_app(repo=accounts.repo, work=self.work, base_url=DOOR,
                                          parts=lambda: self.parts, board=self.board)

    def client(self, sign_in=True):
        client = TestClient(self.app, base_url=DOOR, client=("192.168.1.50", 1), headers={"origin": DOOR})
        if sign_in:
            client.post("/api/login", json={"username": "mint", "password": PASSWORD})
        return client

    def ask(self, text):
        reply = self.client().post("/api/ask", json={"text": text})
        assert reply.status_code == 200, reply.text
        return reply.json()["data"]


def test_the_route():
    door = Door()
    found = door.ask("เปิดไฟล์ pdf ไม่ได้")
    assert found["kind"] == "advice" and set(found["advice"][0]) == {"id", "title", "advice"}
    assert door.ask("อินเทอร์เน็ตแผนกบัญชีใช้ไม่ได้")["kind"] == "known"
    assert door.ask("ลืมรหัสผ่าน")["kind"] == "it"
    assert door.work.my_tickets("mint") == []                       # asking reports nothing


def test_switched_off_parts_are_not_told_through_the_back_door():
    door = Door(chosen({"guides": False, "news": False}))
    assert door.ask("เปิดไฟล์ pdf ไม่ได้")["kind"] == "report"
    assert door.ask("อินเทอร์เน็ตแผนกบัญชีใช้ไม่ได้")["kind"] == "report"
    door.parts = chosen({"report": False})
    reply = door.client().post("/api/ask", json={"text": "ลืมรหัสผ่าน"})
    assert reply.status_code == 403 and reply.json()["error"]["code"] == "part_off"


def test_only_signed_in_staff():
    assert Door().client(sign_in=False).post("/api/ask", json={"text": "x"}).status_code == 401
