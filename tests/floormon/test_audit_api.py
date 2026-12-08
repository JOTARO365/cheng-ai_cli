"""T-33 server side: the audit overview, the run, and the ticket for one finding."""
from __future__ import annotations

import time
from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from floormon.audit.sources import SimDevice, SimNetwork
from floormon.audit.store import AuditStore
from floormon.server.audit_api import create_router

ORIGIN = "http://127.0.0.1:8765"
NET = SimNetwork({"192.168.1.30": SimDevice("00-11-22-33-44-66", (23, 80), ""), "192.168.1.10": SimDevice("00-50-56-AA-BB-01", (22,), "")})


class Who:
    def verify(self, request):
        raw = request.headers.get("x-who")
        return {"user_id": raw.split(":")[0], "role": raw.split(":")[1]} if raw else None


class Work:
    def __init__(self):
        self.made = []

    def open_ticket(self, actor, data):
        self.made.append((actor, data))
        return {"ticket_id": len(self.made)}, True


def build(tmp_path, scope=True):
    if scope:
        (tmp_path / "audit_scope.yaml").write_text(f"allowed: [192.168.1.0/24]\napproved_by: owner\napproved_on: {date.today().isoformat()}\n", encoding="utf-8")
    work = Work()
    app = FastAPI()
    app.include_router(create_router(scope_file=tmp_path / "audit_scope.yaml", store=AuditStore(tmp_path / "audit.json"),
                                     registered=lambda: [{"id": "srv-1", "ip": "192.168.1.10"}], work=work, verifier=Who(),
                                     allowed_origins=frozenset({ORIGIN}), network=NET))
    return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000)), work


def head(who):
    return {"x-who": who, "origin": ORIGIN}


def wait(client):
    for _ in range(100):
        data = client.get("/api/v1/audit", headers=head("kim:it_admin")).json()["data"]
        if not data["running"]:
            return data
        time.sleep(0.05)
    raise AssertionError("still running")


def test_it_only_and_this_machine_only(tmp_path):
    client, _ = build(tmp_path)
    assert client.get("/api/v1/audit").status_code == 403
    assert client.get("/api/v1/audit", headers=head("mint:dept_member")).status_code == 403
    assert client.get("/api/v1/audit", headers={**head("kim:it_admin"), "x-forwarded-for": "8.8.8.8"}).status_code == 403
    assert client.post("/api/v1/audit/run", headers={"x-who": "kim:it_admin"}).status_code == 403          # no Origin


def test_without_a_scope_there_is_no_run(tmp_path):
    client, _ = build(tmp_path, scope=False)
    data = client.get("/api/v1/audit", headers=head("kim:it_admin")).json()["data"]
    assert data["scope"] == {"ok": False, "error": "no_scope"} and data["last"] is None
    assert client.post("/api/v1/audit/run", headers=head("kim:it_admin")).status_code == 409


def test_staff_may_read_but_only_the_owner_or_an_administrator_starts_a_run(tmp_path):
    client, _ = build(tmp_path)
    assert client.post("/api/v1/audit/run", headers=head("sam:it_staff")).status_code == 403
    assert client.post("/api/v1/audit/run", headers=head("kim:it_admin")).status_code == 202
    data = wait(client)
    assert data["error"] == "" and data["last"]["hosts_seen"] == 2 and len(data["assets"]) == 2
    assert data["scope"]["ok"] and data["runs"][0]["worst"] == "high"


def test_a_ticket_is_made_for_one_finding_and_a_missing_one_is_refused(tmp_path):
    client, work = build(tmp_path)
    client.post("/api/v1/audit/run", headers=head("kim:it_admin"))
    last = wait(client)["last"]
    index = next(i for i, f in enumerate(last["findings"]) if f["code"] == "telnet_open")
    made = client.post("/api/v1/audit/ticket", headers=head("sam:it_staff"), json={"index": index})
    assert made.status_code == 201 and made.json()["data"]["ticket_id"] == 1
    actor, data = work.made[0]
    assert actor == "sam" and data["priority"] == "P2" and "telnet open" in data["title"] and "192.168.1.30" in data["title"]
    for bad in (999, -1, "0", None, True):
        assert client.post("/api/v1/audit/ticket", headers=head("sam:it_staff"), json={"index": bad}).status_code == 404


def test_a_script_fingerprint_is_kept_in_the_log_only_under_its_own_key_and_in_its_exact_shape():
    from floormon.server.audit import AuditTrail

    class Rows:
        def __init__(self):
            self.rows = []

        def write_audit(self, actor, action, detail):
            self.rows.append(detail)

    store = Rows()
    trail = AuditTrail(store)
    sha = "59a0182dccff4381e8fa84efe38e8d7cd5a35465c1b881b6d35531f4149a597f"
    trail.record("u", "job_decide", "j1", runbook_sha=sha, other=sha, note="x" + sha)
    row = store.rows[0]
    assert row["runbook_sha"] == sha                              # the one place a 64-hex value is kept
    assert sha not in str(row["other"]) and sha not in str(row["note"])      # anywhere else it still goes through the secret filter
    trail.record("u", "job_decide", "j2", runbook_sha=sha.upper())
    trail.record("u", "job_decide", "j3", runbook_sha=sha + "0")
    assert sha.upper() not in str(store.rows[1]["runbook_sha"]) and sha not in str(store.rows[2]["runbook_sha"])
