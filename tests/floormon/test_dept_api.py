"""T-82 server side: only an IT administrator on this machine; an edit is a request that changes nothing before it is approved;
the canary test runs on a copy; no secret is shown."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from floormon.approvals.repo import MemoryRepo
from floormon.approvals.service import Approvals
from floormon.server.dept_api import create_router

ORIGIN = "http://127.0.0.1:8765"
START = "departments:\n  - id: it\n    name: IT\n  - id: accounting\n    name: Accounting\n    data_class: confidential\n    llm_policy: {provider: local}\n"


class Who:
    def verify(self, request):
        raw = request.headers.get("x-who")
        return {"user_id": raw.split(":")[0], "role": raw.split(":")[1]} if raw else None


def head(who="kim:it_admin"):
    return {"x-who": who, "origin": ORIGIN}


@pytest.fixture
def env(tmp_path):
    cfg = tmp_path / "departments.yaml"
    cfg.write_text(START, encoding="utf-8")
    approvals = Approvals(MemoryRepo(), clock=lambda: datetime.now(timezone.utc))
    app = FastAPI()
    app.include_router(create_router(config_file=cfg, commands=tmp_path / "commands", approvals=approvals, verifier=Who(),
                                     allowed_origins=frozenset({ORIGIN}), members=lambda: {"it": 3}))
    return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000)), approvals, cfg, tmp_path


def approve(approvals, approval_id):
    h = approvals.page(approval_id)["args_hash"]
    approvals.approve(approval_id, approver_sub="owner1", approver_role="owner", seen_hash=h)


def test_only_an_it_administrator_on_this_machine_gets_in(env):
    client, *_ = env
    assert client.get("/api/v1/departments/policy").status_code == 403
    for who in ("mint:dept_member", "sam:it_staff", "boss:owner"):
        assert client.get("/api/v1/departments/policy", headers=head(who)).status_code == 403
        assert client.post("/api/v1/departments/request", headers=head(who), json={"kind": "general", "id": "x1"}).status_code == 403
    assert client.get("/api/v1/departments/policy", headers={**head(), "x-forwarded-for": "8.8.8.8"}).status_code == 403
    assert client.post("/api/v1/departments/canary", headers={"x-who": "kim:it_admin"}).status_code == 403       # no Origin


def test_the_list_shows_the_policy_without_any_secret_and_says_what_is_not_measured(env):
    client, *_ = env
    data = client.get("/api/v1/departments/policy", headers=head()).json()["data"]
    ids = {d["id"]: d for d in data["departments"]}
    assert set(ids) == {"it", "accounting"} and ids["it"]["members"] == 3 and ids["accounting"]["tunnel"] == "denied"
    assert data["measured"] == {"usage": False, "budget": False} and data["templates"] == ["general", "technical"]
    assert not any("password" in k or "key" in k or "token" in k for d in data["departments"] for k in d)


def test_a_request_is_r3_and_changes_nothing_until_it_is_approved_and_applied(env):
    client, approvals, cfg, tmp = env
    body = {"kind": "technical", "id": "infra", "name": "Infra"}
    made = client.post("/api/v1/departments/request", headers=head(), json=body)
    assert made.status_code == 201
    aid = made.json()["data"]["approval_id"]
    assert approvals.page(aid)["risk"] == "R3" and "infra" not in cfg.read_text(encoding="utf-8")
    early = client.post("/api/v1/departments/apply", headers=head(), json={**body, "approval_id": aid})
    assert early.status_code >= 400 and "infra" not in cfg.read_text(encoding="utf-8")                          # not approved yet
    approve(approvals, aid)
    done = client.post("/api/v1/departments/apply", headers=head(), json={**body, "approval_id": aid})
    assert done.status_code == 201 and "infra" in cfg.read_text(encoding="utf-8") and (tmp / "commands" / "infra.json").is_file()
    assert not (tmp / "rag").exists()
    assert client.post("/api/v1/departments/apply", headers=head(), json={**body, "approval_id": aid}).status_code >= 400   # once
    assert "infra" in {d["id"] for d in client.get("/api/v1/departments/policy", headers=head()).json()["data"]["departments"]}


def test_an_approval_for_one_department_cannot_apply_another(env):
    client, approvals, cfg, _ = env
    aid = client.post("/api/v1/departments/request", headers=head(), json={"kind": "general", "id": "one1"}).json()["data"]["approval_id"]
    approve(approvals, aid)
    wrong = client.post("/api/v1/departments/apply", headers=head(), json={"kind": "general", "id": "two2", "approval_id": aid})
    assert wrong.status_code >= 400 and "two2" not in cfg.read_text(encoding="utf-8")


@pytest.mark.parametrize("body", [
    {"kind": "shell", "id": "x1"}, {"kind": "general", "id": "it"}, {"kind": "general", "id": "Bad Id"}, {"kind": "general"},
    {"kind": "general", "id": "x1", "data_class": "confidential"},          # needs a local model, which a request cannot set
    {"kind": "general", "id": "x1", "isolation": 7},
])
def test_a_bad_request_is_refused_and_asks_for_nothing(env, body):
    client, approvals, cfg, _ = env
    assert client.post("/api/v1/departments/request", headers=head(), json=body).status_code == 400


def test_tools_and_other_fields_cannot_be_sent_in_a_request(env):
    client, _, cfg, _ = env
    got = client.post("/api/v1/departments/request", headers=head(), json={"kind": "general", "id": "x1", "tools": ["shell"], "persona": "x"})
    assert got.status_code == 201                                                  # the extras are not read: the row comes from the template
    assert "shell" not in cfg.read_text(encoding="utf-8")


def test_text_in_a_name_is_returned_as_data_and_the_config_never_changes_on_a_request(env):
    client, _, cfg, _ = env
    before = cfg.read_text(encoding="utf-8")
    name = "<img src=x onerror=alert(1)>"
    made = client.post("/api/v1/departments/request", headers=head(), json={"kind": "general", "id": "x1", "name": name})
    assert made.status_code == 201 and cfg.read_text(encoding="utf-8") == before


def test_the_canary_runs_on_a_copy_and_reports(env):
    client, _, cfg, tmp = env
    got = client.post("/api/v1/departments/canary", headers=head()).json()["data"]
    assert got["passed"] is True and got["departments"] == 2 and got["checked"] == 2 and "at" in got
    assert client.get("/api/v1/departments/policy", headers=head()).json()["data"]["canary"]["passed"] is True
    assert not (tmp / "it").exists() and not (tmp / "rag").exists()


def test_a_broken_file_is_said_and_nothing_is_built_on_it(env):
    client, _, cfg, _ = env
    cfg.write_text("departments: [not an object]\n", encoding="utf-8")
    data = client.get("/api/v1/departments/policy", headers=head()).json()["data"]
    assert data["departments"] == [] and data["problem"]
    assert client.post("/api/v1/departments/request", headers=head(), json={"kind": "general", "id": "x1"}).status_code == 409
    assert client.post("/api/v1/departments/canary", headers=head()).status_code == 409


def test_without_approvals_nothing_can_be_requested(tmp_path):
    cfg = tmp_path / "departments.yaml"
    cfg.write_text(START, encoding="utf-8")
    app = FastAPI()
    app.include_router(create_router(config_file=cfg, commands=tmp_path / "c", approvals=None, verifier=Who(), allowed_origins=frozenset({ORIGIN})))
    client = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000))
    assert client.post("/api/v1/departments/request", headers=head(), json={"kind": "general", "id": "x1"}).status_code == 503
