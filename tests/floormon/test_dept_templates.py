"""T-81: adding a department from a template: only R3 can make it, the template's tools cannot be raised, the program writes a command file and
never the folders, and the canary test runs for every department including the new one."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from floormon.approvals.repo import MemoryRepo
from floormon.approvals.service import ApprovalError, Approvals
from floormon.departments.core import parse_departments
from floormon.departments.templates import TemplateError, apply_add, build_department, command_file, load_template, request_add, run_canary
from floormon.departments.templates.request import check_of

ROOT = Path(__file__).resolve().parents[2]
EXISTING = parse_departments([{"id": "it", "name": "IT"}, {"id": "accounting", "data_class": "confidential", "llm_policy": {"provider": "local"}}])


def test_both_templates_load_and_give_nothing_dangerous():
    for kind in ("general", "technical"):
        t = load_template(kind)
        assert t["kind"] == kind and not {"shell", "web", "web_search", "code_run"} & set(t["tools"])
    assert load_template("technical")["channels"]["tunnel"] == "denied"
    for bad in ("shell", "", None, "../general", 5):
        with pytest.raises(TemplateError):
            load_template(bad)


def test_a_department_row_is_built_from_the_template_and_checked_like_the_whole_file():
    row = build_department("general", "sales2", {"name": "Sales 2"}, existing=EXISTING)
    assert row["id"] == "sales2" and row["tools"] == load_template("general")["tools"] and row["isolation"] == 2 and "kind" not in row
    conf = build_department("general", "hr2", {"data_class": "confidential", "llm_policy": {"provider": "local"}}, existing=EXISTING)
    assert conf["data_class"] == "confidential"


@pytest.mark.parametrize("args", [
    ("general", "it", {}), ("general", "Bad Id", {}), ("general", "../x", {}), ("nope", "x1", {}),
    ("general", "x1", {"tools": ["shell"]}),                                   # tools cannot be raised by the request
    ("general", "x1", {"tools": []}), ("general", "x1", {"kind": "technical"}),
    ("general", "x1", {"data_class": "confidential"}),                         # a confidential department needs a local model
    ("general", "x1", {"data_class": "confidential", "isolation": 1, "llm_policy": {"provider": "local"}}),
    ("general", "x1", {"accepts_handoff_from": ["ghost"]}), ("general", "x1", "x"), ("general", 5, {}),
])
def test_a_request_that_asks_for_more_than_the_template_gives_is_refused(args):
    with pytest.raises(TemplateError):
        build_department(args[0], args[1], args[2], existing=EXISTING)


def clock():
    return datetime.now(timezone.utc)


def test_the_request_is_r3_for_it_admin_only_and_the_page_shows_what_will_be_made():
    approvals = Approvals(MemoryRepo(), clock=clock)
    row = build_department("technical", "infra", {"name": "Infra"}, existing=EXISTING)
    made = request_add(approvals, requester="kim", role="it_admin", kind="technical", row=row)
    assert made["risk"] == "R3"
    page = approvals.page(made["approval_id"])
    assert "infra" in page["sentence"] and "technical" in page["sentence"] and "Infra" in page["sentence"]
    for role in ("it_staff", "dept_member", "owner"):
        with pytest.raises(ApprovalError) as err:
            request_add(approvals, requester="x", role=role, kind="technical", row=row)
        assert err.value.status == 403


def approved(approvals, made):
    h = approvals.page(made["approval_id"])["args_hash"]
    approvals.approve(made["approval_id"], approver_sub="owner1", approver_role="owner", seen_hash=h)


def test_after_the_approval_the_program_writes_the_config_and_a_command_file_and_makes_no_folders(tmp_path):
    approvals = Approvals(MemoryRepo(), clock=clock)
    cfg, commands = tmp_path / "departments.yaml", tmp_path / "commands"
    cfg.write_text("departments:\n  - id: it\n    name: IT\n", encoding="utf-8")
    row = build_department("technical", "infra", {"name": "Infra"}, existing=parse_departments([{"id": "it"}]))
    made = request_add(approvals, requester="kim", role="it_admin", kind="technical", row=row)
    with pytest.raises(ApprovalError):
        apply_add(approvals, made["approval_id"], kind="technical", row=row, config_file=cfg, commands=commands)        # not approved yet
    assert "infra" not in cfg.read_text(encoding="utf-8")
    approved(approvals, made)
    path = apply_add(approvals, made["approval_id"], kind="technical", row=row, config_file=cfg, commands=commands)
    assert "infra" in cfg.read_text(encoding="utf-8") and parse_departments(__import__("yaml").safe_load(cfg.read_text(encoding="utf-8"))).get("infra")
    spec = json.loads(path.read_text(encoding="utf-8"))
    assert spec["dept"] == "infra" and spec["approval"] == made["approval_id"] and spec["sha256"] == check_of(spec)
    assert not (tmp_path / "rag").exists() and not (tmp_path / "infra").exists()                   # no folders from the program
    with pytest.raises(ApprovalError):
        apply_add(approvals, made["approval_id"], kind="technical", row=row, config_file=cfg, commands=commands)        # once


def test_an_approval_for_one_department_cannot_make_another(tmp_path):
    approvals = Approvals(MemoryRepo(), clock=clock)
    cfg = tmp_path / "departments.yaml"
    cfg.write_text("departments: []\n", encoding="utf-8")
    one = build_department("general", "one1", {}, existing=None)
    other = build_department("general", "two2", {}, existing=None)
    made = request_add(approvals, requester="kim", role="it_admin", kind="general", row=one)
    approved(approvals, made)
    with pytest.raises(ApprovalError):
        apply_add(approvals, made["approval_id"], kind="general", row=other, config_file=cfg, commands=tmp_path / "c")
    with pytest.raises(ApprovalError):
        apply_add(approvals, made["approval_id"], kind="technical", row=one, config_file=cfg, commands=tmp_path / "c")  # another template
    assert "two2" not in cfg.read_text(encoding="utf-8")


def test_the_canary_test_covers_every_department_including_a_new_one(tmp_path):
    cfg = parse_departments([{"id": "it"}, {"id": "accounting", "data_class": "confidential", "llm_policy": {"provider": "local"}},
                             build_department("general", "newdept", {}, existing=EXISTING)])
    report = run_canary(cfg, tmp_path)
    assert report == {"departments": 3, "checked": 6, "breaches": [], "passed": True}


def test_the_canary_test_can_fail(tmp_path, monkeypatch):
    from floormon.departments.rag import index
    cfg = parse_departments([{"id": "it"}, {"id": "sales"}])
    real = index.RagIndex.answer
    monkeypatch.setattr(index.RagIndex, "answer", lambda self, q: {"found": True, "note": "", "sources": []})        # an index that finds everything
    assert run_canary(cfg, tmp_path)["passed"] is False
    monkeypatch.setattr(index.RagIndex, "answer", real)
    assert run_canary(cfg, tmp_path)["passed"] is True


def test_the_command_file_is_written_in_one_piece_and_the_script_checks_it(tmp_path):
    row = build_department("general", "sales2", {}, existing=None)
    path = command_file(tmp_path, "a" * 32, row, "general")
    spec = json.loads(path.read_text(encoding="utf-8"))
    text = "|".join(str(spec[k]) for k in ("approval", "dept", "kind", "isolation", "data_class"))
    assert spec["sha256"] == hashlib.sha256(text.encode()).hexdigest() and not list(tmp_path.glob("*.tmp"))


def test_the_script_is_a_dry_run_by_default_and_refuses_a_changed_file(tmp_path):
    ps = ROOT / "scripts" / "ops" / "windows" / "provision_dept.ps1"
    text = ps.read_text(encoding="utf-8")
    assert text.isascii() and "if (-not $Apply)" in text and "fm-dept-" in text and "T-70" in text
    row = build_department("general", "sales2", {}, existing=None)
    path = command_file(tmp_path, "b" * 32, row, "general")
    shell = next((c for c in ("pwsh", "powershell") if subprocess.run(["where", c], capture_output=True).returncode == 0), None)
    if shell is None:
        pytest.skip("no PowerShell here")
    ok = subprocess.run([shell, "-NoProfile", "-File", str(ps), "-Command", str(path)], capture_output=True, text=True, timeout=60)
    assert ok.returncode == 0 and "Dry run" in ok.stdout and "PLAN  create" in ok.stdout
    assert not (ROOT / "data" / "rag" / "sales2").exists()
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec["dept"] = "other"
    path.write_text(json.dumps(spec), encoding="utf-8")
    bad = subprocess.run([shell, "-NoProfile", "-File", str(ps), "-Command", str(path)], capture_output=True, text=True, timeout=60)
    assert bad.returncode == 1 and "changed" in (bad.stdout + bad.stderr)
