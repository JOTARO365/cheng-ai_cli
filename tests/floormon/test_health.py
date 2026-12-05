"""
tests/floormon/test_health.py
-----------------------------
T-96: the system's look at itself, the incident when it is in trouble, and the diagnostics bundle that
must never carry a secret.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_health.py -q
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from floormon.accounts import passwords
from floormon.accounts.repo import MemoryRepo as AccountRepo
from floormon.accounts.service import AccountService
from floormon.health import checks, diagnostics
from floormon.health.watch import QUIET, HealthWatch
from floormon.server.app import create_app
from floormon.server.run import _LabStore

NOW = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)
GB = checks.GB
ORIGIN = "http://127.0.0.1:8765"


@pytest.fixture(autouse=True)
def _quick_hashes(monkeypatch):
    monkeypatch.setattr(passwords, "SCRYPT_N", 2 ** 4)
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)


# ── grading ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("free,total,expected", [
    (100 * GB, 200 * GB, "ok"),
    (30 * GB, 200 * GB, "ok"),                # 15 %
    (20 * GB, 200 * GB, "ok"),                # exactly 10 % is not below it
    (19 * GB, 200 * GB, "warn"),              # 9.5 %
    (15 * GB, 200 * GB, "warn"),              # 7.5 %
    (6.1 * GB, 200 * GB, "warn"),             # 3.05 %
    (5.9 * GB, 200 * GB, "bad"),              # 2.95 %: below 3 %
    (1.5 * GB, 200 * GB, "bad"),              # 0.75 %
    (0.6 * GB, 200 * GB, "bad"),              # under 1 GB as well
    (0, 200 * GB, "bad"),
    (1.5 * GB, 4 * GB, "warn"),               # a small disk: 37 % free but under 2 GB
    (0.9 * GB, 4 * GB, "bad"),                # under 1 GB
    (10, 0, "unknown"),
])
def test_space_grades(free, total, expected):
    assert checks.judge_space(int(free), int(total), checks.DISK_WARN_FRACTION, checks.DISK_BAD_FRACTION,
                              checks.DISK_WARN_BYTES, checks.DISK_BAD_BYTES) == expected


def test_one_check_per_drive_and_an_unreadable_drive_is_unknown_not_ok(tmp_path):
    fake = {"C:\\": (200 * GB, 0, 0.6 * GB), "D:\\": (250 * GB, 0, 100 * GB)}

    def usage(anchor):
        if anchor == "E:\\":
            raise OSError("no such drive")
        return fake[anchor]

    paths = [Path("C:\\data"), Path("C:\\repo"), Path("D:\\work"), Path("E:\\x")]
    result = {c["id"]: c for c in checks.disks(paths, usage)}
    assert set(result) == {"disk:C:\\", "disk:D:\\", "disk:E:\\"} or os.name != "nt"
    if os.name == "nt":
        assert result["disk:C:\\"]["state"] == "bad" and result["disk:C:\\"]["code"] == "disk_low"
        assert result["disk:D:\\"]["state"] == "ok" and result["disk:E:\\"]["state"] == "unknown"


def test_memory_grades_and_unreadable_is_unknown():
    assert checks.memory(lambda: (8 * GB, 5 * GB))["state"] == "ok"
    assert checks.memory(lambda: (8 * GB, int(0.9 * GB)))["state"] == "warn"
    assert checks.memory(lambda: (8 * GB, int(0.3 * GB)))["state"] == "bad"
    assert checks.memory(lambda: None)["state"] == "unknown"


def test_this_computer_gives_real_numbers():
    real = checks.read_memory()
    assert real is None or (real[0] > 0 and 0 <= real[1] <= real[0])
    found = checks.disks([Path(__file__)])
    assert found and found[0]["state"] in ("ok", "warn", "bad")


# ── database and jobs ───────────────────────────────────────────────────────

def test_the_database_answers_fails_or_hangs():
    ok = SimpleNamespace(list_incidents=lambda limit=1: [])
    assert checks.database(ok)["state"] == "ok"

    def boom(limit=1):
        raise ConnectionError("down")
    bad = checks.database(SimpleNamespace(list_incidents=boom))
    assert bad["state"] == "bad" and bad["code"] == "store_error" and bad["value"]["error"] == "ConnectionError"
    slow = checks.database(SimpleNamespace(list_incidents=lambda limit=1: time.sleep(1.0)), seconds=0.2)
    assert slow["state"] == "bad" and slow["code"] == "no_answer_in_time"


def test_a_job_that_has_ended_is_bad():
    async def forever():
        await asyncio.sleep(60)

    async def dies():
        raise RuntimeError("boom")

    async def main():
        live = asyncio.create_task(forever(), name="a-live-one")
        dead = asyncio.create_task(dies(), name="a-dead-one")
        await asyncio.sleep(0.05)
        both = checks.jobs([live, dead])
        alone = checks.jobs([live])
        live.cancel()
        return both, alone

    both, alone = asyncio.run(main())
    assert both["state"] == "bad" and both["code"] == "job_ended" and both["value"]["ended"] == ["a-dead-one:RuntimeError"]
    assert alone["state"] == "ok" and alone["value"]["running"] == 1


def test_a_pulled_switch_is_shown_and_overall_is_the_worst(tmp_path):
    assert checks.switches({"ai": "on", "remediation": "on"})["state"] == "ok"
    pulled = checks.switches({"ai": "off", "remediation": "on"})
    assert pulled["state"] == "warn" and pulled["value"]["off"] == ["ai"]
    report = checks.run_all(paths=[tmp_path], store=SimpleNamespace(list_incidents=lambda limit=1: []), tasks=[],
                            switch_state={"ai": "off"}, clock=lambda: NOW)
    assert report["at"] == NOW.isoformat() and report["overall"] in ("warn", "bad")
    assert {c["id"].split(":")[0] for c in report["checks"]} >= {"disk", "memory", "database", "jobs", "switches"}


# ── telling IT ──────────────────────────────────────────────────────────────

class Store:
    def __init__(self):
        self.made = []

    def open_incident(self, summary, affected, root, cause, detail):
        incident = SimpleNamespace(incident_id=uuid4(), status="open", summary=summary, detail=detail)
        self.made.append(incident)
        return incident.incident_id


def test_one_incident_per_bad_check_then_quiet_for_a_day_and_news_again_after_recovery():
    clock = {"now": NOW}
    state = {"disk": "bad"}

    def look():
        return {"at": clock["now"].isoformat(), "overall": state["disk"],
                "checks": [{"id": "disk:C:\\", "state": state["disk"], "code": "disk_low", "value": {"free_gb": 0.6}},
                           {"id": "memory", "state": "warn", "code": "memory_low", "value": {}}]}

    store = Store()
    watch = HealthWatch(store, look, clock=lambda: clock["now"])
    assert [m["check"] for m in watch.look()] == ["disk:C:\\"]                  # warn does not open one
    assert watch.look() == []                                                  # already told
    detail = store.made[0].detail
    assert detail["kind"] == "system_health" and detail["check"] == "disk:C:\\" and detail["value"] == {"free_gb": 0.6}
    clock["now"] += QUIET + timedelta(minutes=1)
    assert len(watch.look()) == 1                                              # a day on, still bad: tell again
    state["disk"] = "ok"
    assert watch.look() == []
    state["disk"] = "bad"
    assert len(watch.look()) == 1                                              # recovered, bad again: news at once


# ── the bundle ──────────────────────────────────────────────────────────────

def test_the_bundle_has_what_helps_and_none_of_the_planted_secrets():
    canaries = ["Tr0ub4dor&3xyz", "AKIAIOSFODNN7EXAMPLE", "ghp_0123456789abcdefghijklmnopqrstuvwxyzAB", "somchai.k@example-company.co.th",
                "192.168.77.12", "081-234-5678", "hunter2hunter2"]
    log_lines = [f"INFO web password: {canaries[0]} for user", f"WARN found {canaries[1]} in config", f"ERROR token is {canaries[6]}",
                 f"INFO login by {canaries[3]} from {canaries[4]} phone {canaries[5]}", f"INFO push used {canaries[2]}"]
    env = {"FM_PG_PASSWORD": "super-secret-value-xyz", "FM_AUTH": "password", "PATH": "C:\\secret-path-xyz", "FM_SECRETS_DIR": "C:\\hidden-folder-xyz"}
    data = diagnostics.build(health={"overall": "ok", "checks": []}, switch_state={"ai": "on", "remediation": "off"},
                             env_names=sorted(env), config_versions={"notify": 3, "lan": None}, log_lines=log_lines, version="test", now=lambda: NOW)
    archive = zipfile.ZipFile(io.BytesIO(data))
    assert sorted(archive.namelist()) == ["README.txt", "configs.json", "health.json", "log_tail.txt", "settings.json", "switches.json", "system.json"]
    everything = "\n".join(archive.read(n).decode("utf-8") for n in archive.namelist())
    for secret in canaries + ["super-secret-value-xyz", "C:\\secret-path-xyz", "hidden-folder-xyz"]:
        assert secret not in everything, secret
    assert json.loads(archive.read("settings.json")) == {"set": ["FM_AUTH", "FM_PG_PASSWORD", "FM_SECRETS_DIR"]}    # names only, and only FM_*
    assert json.loads(archive.read("configs.json")) == {"lan": {"latest_version": None}, "notify": {"latest_version": 3}}
    assert json.loads(archive.read("switches.json")) == {"ai": "on", "remediation": "off"}
    assert "[secret]" in archive.read("log_tail.txt").decode() and json.loads(archive.read("system.json"))["python"]


def test_the_log_tail_is_cut_and_the_ring_keeps_the_newest_lines():
    ring = diagnostics.RingLog(size=3)
    logger = logging.getLogger("floormon.test.ring")
    logger.setLevel(logging.INFO)
    logger.addHandler(ring)
    try:
        for i in range(6):
            logger.info("line %d", i)
    finally:
        logger.removeHandler(ring)
    assert [l.split("line ")[-1] for l in ring.lines] == ["3", "4", "5"]
    assert len(diagnostics.mask("x" * 5000)) <= diagnostics.LINE_MAX
    diagnostics.install_ring()
    diagnostics.install_ring()
    assert logging.getLogger().handlers.count(diagnostics.RING) == 1


# ── through the whole app ───────────────────────────────────────────────────

def test_health_and_the_bundle_through_the_whole_app(tmp_path):
    accounts = AccountService(AccountRepo(), now=lambda: datetime.now(timezone.utc))
    app = create_app(store=_LabStore(), floor_data={}, accounts=accounts, monitoring=True, public_base_url=ORIGIN,
                     allowed_origins=frozenset({ORIGIN}), setup_dir=tmp_path / "setup")
    boss = accounts.create_first_owner("boss", "Boss", "owner-pass-phrase-83x")
    for name, role in (("ada", "it_admin"), ("sam", "it_staff"), ("mint", "dept_member")):
        accounts.create_user(boss, username=name, name=name.title(), role=role, dept="it", password=f"phrase-83x-{len(name)}-ok")
        accounts.repo.update_user(name, must_change=False)

    def signed(name):
        c = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000), headers={"origin": ORIGIN})
        assert c.post("/api/v1/auth/login", json={"username": name, "password": f"phrase-83x-{len(name)}-ok"}).status_code == 200
        return c

    anonymous = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000))
    assert anonymous.get("/api/v1/health").status_code in (401, 403)
    assert signed("mint").get("/api/v1/health").status_code == 403
    staff, admin = signed("sam"), signed("ada")
    report = staff.get("/api/v1/health").json()["data"]
    assert report["overall"] in ("ok", "warn", "bad", "unknown") and {c["id"].split(":")[0] for c in report["checks"]} >= {"disk", "memory", "database", "jobs", "switches"}
    assert staff.get("/api/v1/health/diagnostics").status_code == 403                    # not for IT staff
    other_computer = TestClient(app, base_url=ORIGIN, client=("192.168.1.9", 50000))
    assert other_computer.get("/api/v1/health").status_code in (401, 403)
    download = admin.get("/api/v1/health/diagnostics")
    assert download.status_code == 200 and download.headers["content-type"] == "application/zip"
    assert "vissanix-diagnostics-" in download.headers["content-disposition"] and download.headers["cache-control"] == "no-store"
    assert "README.txt" in zipfile.ZipFile(io.BytesIO(download.content)).namelist()


def test_the_health_answer_says_who_is_asking_so_the_page_offers_only_what_they_may_do():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import floormon.server.health_api as module

    class Verifier:
        def verify(self, request):
            return {"user_id": "it1", "role": "it_staff"}

    module._is_direct_local_browser = lambda request: True
    app = FastAPI()
    app.include_router(module.create_router(look=lambda: {"at": "x", "overall": "ok", "checks": []}, bundle=lambda report: b"zip", verifier=Verifier()))
    data = TestClient(app).get("/api/v1/health").json()["data"]
    assert data["me"] == {"sub": "it1", "role": "it_staff"} and data["overall"] == "ok"
