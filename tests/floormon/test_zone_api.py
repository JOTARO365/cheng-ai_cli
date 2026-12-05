"""T-14 server side: the zones overview.  Read only, IT only, this machine only; the zone shown is the one of the
real peer; the zone feature is shown as off until its environment test has passed; gate requests are listed."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from floormon.approvals.repo import MemoryRepo
from floormon.approvals.service import Approvals
from floormon.gate import Gate
from floormon.server.zone_api import create_router
from floormon.zones import envcheck, parse_zones
from floormon.zones.findings import Findings

ZONES = parse_zones([{"id": "office", "trust": "trusted", "cidrs": ["127.0.0.0/8"]}, {"id": "guest", "trust": "untrusted", "cidrs": ["192.168.50.0/24"]}])


class Who:
    def verify(self, request):
        raw = request.headers.get("x-who")
        return {"user_id": raw.split(":")[0], "role": raw.split(":")[1]} if raw else None


def build(tmp_path):
    approvals = Approvals(MemoryRepo(), clock=lambda: datetime.now(timezone.utc))
    findings = Findings()
    app = FastAPI()
    app.include_router(create_router(zones=ZONES, env_file=tmp_path / "zone_env.json", findings=findings, approvals=approvals, verifier=Who()))
    return TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)), approvals, findings


def test_only_signed_in_it_users_on_this_machine_see_it(tmp_path):
    client, _, _ = build(tmp_path)
    assert client.get("/api/v1/zones").status_code == 403
    assert client.get("/api/v1/zones", headers={"x-who": "mint:dept_member"}).status_code == 403
    assert client.get("/api/v1/zones", headers={"x-who": "kim:it_admin"}).status_code == 200
    assert client.get("/api/v1/zones", headers={"x-who": "kim:it_admin", "x-forwarded-for": "8.8.8.8"}).status_code == 403   # a proxied request is not local


def test_the_feature_is_off_until_the_environment_test_passes_and_the_zone_is_the_peers(tmp_path):
    client, _, _ = build(tmp_path)
    data = client.get("/api/v1/zones", headers={"x-who": "kim:it_admin"}).json()["data"]
    assert data["enabled"] is False and data["enabled_note"] == "env_not_passed"
    assert data["me"] == {"zone": "office", "trusted": True, "address": "127.0.0.1"}
    assert [z["id"] for z in data["zones"]] == ["office", "guest"]
    envcheck.record(tmp_path / "zone_env.json", [envcheck.local_test(), envcheck.lan_result("192.168.10.7", "192.168.10.7")])
    assert client.get("/api/v1/zones", headers={"x-who": "kim:it_admin"}).json()["data"]["enabled"] is True


def test_findings_and_waiting_requests_are_listed_and_a_second_sighting_only_counts(tmp_path):
    client, approvals, findings = build(tmp_path)
    row = {"kind": "zone_breach", "subject": "guest->office", "summary": "x reached y", "severity": "high"}
    assert findings.add([row]) == 1 and findings.add([row]) == 0
    gate = Gate(approvals)
    guest = ZONES.zone_of("192.168.50.2")
    assert gate.check(person_sub="mint", person_role="dept_member", zone=guest, action="file_download", resource="docs/a.pdf", size_kb=5).state == "pending_approval"
    data = client.get("/api/v1/zones", headers={"x-who": "kim:it_admin"}).json()["data"]
    assert data["findings"][0]["count"] == 2
    assert data["pending"] == 1 and data["requests"][0]["action"] == "gate.file_download" and data["requests"][0]["status"] == "open"


def test_it_only_reads_nothing_can_be_changed_here(tmp_path):
    client, _, _ = build(tmp_path)
    for method in (client.post, client.put, client.delete, client.patch):
        assert method("/api/v1/zones", headers={"x-who": "kim:it_admin", "origin": "http://127.0.0.1"}).status_code == 405
