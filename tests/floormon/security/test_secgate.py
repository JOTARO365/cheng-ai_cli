"""
tests/floormon/security/test_secgate.py
----------------------------------------
T-37: the security gate finds what it is written to find, accepts what has been reviewed (and says so), and
does not call something checked that it could not check.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/security/test_secgate.py -q
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from floormon.secgate import __main__ as cli
from floormon.secgate import checks


def write(root: Path, name: str, text: str) -> str:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return name


# ── secrets ─────────────────────────────────────────────────────────────────

def test_a_real_looking_key_is_found_wherever_it_is(tmp_path):
    files = [write(tmp_path, "floormon/a.py", 'KEY = "AKIAQWERTYUIOPASDFGH"\n'),
             write(tmp_path, "docs/note.md", "token ghp_" + "Ab3dE6gH9jK2mN5pQ8sT1vW4yZ7cF0hJ3kL6"),
             write(tmp_path, "scripts/run.ps1", '$password = "S3cretValue-9981-real"\n')]
    found = checks.secrets(tmp_path, files)
    assert found["status"] == "fail"
    text = " ".join(found["findings"])
    assert "floormon/a.py:1: AWS access key" in text and "docs/note.md" in text and "scripts/run.ps1:1: password in an assignment" in text


def test_made_up_values_in_tests_and_docs_and_the_planted_canaries_are_not_reported(tmp_path):
    files = [write(tmp_path, "tests/t.py", 'password = "phrase-83x-12-long-ok"\nauth = "eyJabcdefghijk.eyJabcdefghijk.abcdefghijk"\n'),
             write(tmp_path, "floormon/hardening/canary.py", 'X = "AKIAQWERTYUIOPASDFGH"\n'),
             write(tmp_path, "docs/x.md", "AKIAIOSFODNN7EXAMPLE and sk-… are examples"),
             write(tmp_path, "floormon/b.py", 'token = "<your token here>"\npassword = "changeme"\n')]
    assert checks.secrets(tmp_path, files)["status"] == "pass"


def test_a_private_key_needs_a_body_not_only_a_header(tmp_path):
    header_only = write(tmp_path, "tests/x.py", 'text = "-----BEGIN RSA PRIVATE KEY-----"\n')
    real = write(tmp_path, "floormon/k.txt", "-----BEGIN RSA PRIVATE KEY-----\n" + "MIIEowIBAAKCAQEAu1SU1LfVLPHCozMxH2Mo4lgOEePzNm0tRgeLezV6ffAt0gun\n" * 2)
    assert checks.secrets(tmp_path, [header_only])["status"] == "pass"
    found = checks.secrets(tmp_path, [real])
    assert found["status"] == "fail" and "private key" in found["findings"][0]


def test_a_tracked_file_named_like_a_secret_is_reported_but_an_example_file_is_not(tmp_path):
    files = [write(tmp_path, ".env", "A=1"), write(tmp_path, "deploy/db/secrets/fm_control_password", "x"), write(tmp_path, ".env.example", "A=1"), write(tmp_path, "keys/server.pem", "x")]
    found = checks.secrets(tmp_path, files)["findings"]
    assert len(found) == 3 and not any(".env.example" in f for f in found)


# ── risky code ──────────────────────────────────────────────────────────────

RISKY = '''
import os, pickle, subprocess, yaml
def f(cur, name, data):
    subprocess.run("ls " + name, shell=True)
    os.system("echo " + name)
    pickle.loads(data)
    yaml.load(data)
    eval(name)
    cur.execute(f"SELECT * FROM t WHERE a = {name}")
    cur.execute("SELECT * FROM t WHERE a = " + name)
    cur.execute("SELECT * FROM t WHERE a = %s" % name)
    cur.execute("SELECT {}".format(name))
'''
SAFE = '''
import subprocess, yaml
def f(cur, name):
    subprocess.run(["ls", name])
    yaml.safe_load(name)
    yaml.load(name, Loader=yaml.SafeLoader)
    cur.execute("SELECT * FROM t WHERE a = ?", (name,))
    cur.execute("SELECT * FROM t " "WHERE b = 1")
    text = "mentioning shell=True and os.system( in a string or a comment is fine"  # shell=True
'''


def test_every_risky_call_is_found_and_the_safe_forms_are_not(tmp_path):
    bad = checks.risky_code(tmp_path, [write(tmp_path, "floormon/bad.py", RISKY)])
    kinds = " | ".join(bad["findings"])
    for expected in ("shell=True", "os.system", "pickle.loads", "yaml.load without a safe loader", "eval()", "SQL string built"):
        assert expected in kinds, expected
    assert len([f for f in bad["findings"] if "SQL string" in f]) == 4
    assert checks.risky_code(tmp_path, [write(tmp_path, "floormon/good.py", SAFE)])["status"] == "pass"


def test_a_reviewed_call_is_accepted_with_its_reason_shown_and_not_hidden(tmp_path):
    code = 'import os\nos.system(\n    "reboot"  # secgate: ok - the owner-run maintenance script, fixed text\n)\n'
    found = checks.risky_code(tmp_path, [write(tmp_path, "floormon/m.py", code)])
    assert found["status"] == "pass" and "1 accepted on purpose" in found["detail"]
    assert "accepted: the owner-run maintenance script" in found["findings"][0]


def test_tests_and_a_file_that_does_not_parse_are_handled(tmp_path):
    files = [write(tmp_path, "tests/t.py", "import os\nos.system('x')\n"), write(tmp_path, "floormon/broken.py", "def (:\n")]
    found = checks.risky_code(tmp_path, files)
    assert found["status"] == "fail" and found["findings"] == ["floormon/broken.py: does not parse"]


# ── vendor, dependencies, wording ───────────────────────────────────────────

def test_a_vendored_binary_must_match_its_checksum(tmp_path):
    binary = tmp_path / "vendor" / "tool" / "tool"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"real bytes")
    (binary.parent / "tool.sha256").write_text(hashlib.sha256(b"real bytes").hexdigest() + "  tool\n")
    assert checks.vendor(tmp_path)["status"] == "pass"
    binary.write_bytes(b"swapped bytes")
    found = checks.vendor(tmp_path)
    assert found["status"] == "fail" and "checksum differs" in found["findings"][0]
    binary.unlink()
    assert checks.vendor(tmp_path)["status"] == "not_run"                       # not here: not checked, and it says so
    assert checks.vendor(tmp_path / "nowhere")["status"] == "pass"


def test_every_requirement_of_the_system_must_be_pinned_and_extras_are_only_listed(tmp_path):
    write(tmp_path, "requirements.txt", "fastapi>=0.110\nhttpx>=0.27  # client\n")
    write(tmp_path, "requirements-extra.txt", "# OPTIONAL\nlangchain>=1.0\n")
    assert checks.dependencies(tmp_path)["status"] == "fail"                    # no lock at all
    write(tmp_path, "requirements.lock", "# header\nfastapi==0.115.0\n")
    found = checks.dependencies(tmp_path)
    assert found["status"] == "fail" and "httpx>=0.27: not pinned" in found["findings"][0]
    write(tmp_path, "requirements.lock", "fastapi==0.115.0\nhttpx==0.27.2\n")
    found = checks.dependencies(tmp_path)
    assert found["status"] == "pass" and any("optional extra" in f for f in found["findings"])
    assert "known vulnerabilities were NOT checked" in found["detail"] or "pip-audit is installed" in found["detail"]


def test_a_claim_that_something_is_fully_secure_is_found(tmp_path):
    files = [write(tmp_path, "docs/a.md", "ระบบนี้ปลอดภัย 100% แน่นอน\n"), write(tmp_path, "docs/b.md", "ไม่มีระบบที่กันได้ 100% และ this is not completely secure\n")]
    found = checks.overclaims(tmp_path, files)
    assert found["status"] == "fail" and found["findings"] == ["docs/a.md:1"]


# ── the whole gate ──────────────────────────────────────────────────────────

def test_the_gate_on_this_repository_passes_and_lists_every_sec_item_honestly():
    report = checks.run_all(with_red_team=False)
    assert report["overall"] == "pass", report["failed"]
    ids = [i["id"] for i in report["items"]]
    assert ids == [f"SEC-{n}" for n in range(1, 11)]
    states = {i["id"]: i["state"] for i in report["items"]}
    assert states["SEC-6"] == "partial"                                          # built and tested for the assistant page only; the note says what is not covered
    assert all(i["not_covered"] for i in report["items"] if i["state"] == "partial")
    assert any(c["id"] == "dependencies" and "NOT checked" in c["detail"] or "pip-audit is installed" in c["detail"] for c in report["checks"])


def test_the_report_renders_and_the_exit_code_follows_the_result(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "run_all", lambda **kw: {"checks": [{"id": "x", "title": "X", "status": "fail", "detail": "d", "findings": ["f1"]}], "items": [], "failed": ["x"],
                                                      "not_run": [], "overall": "fail", "files": 3, "limits": ["l"]})
    assert cli.main(["--out", str(tmp_path / "out"), "--no-red-team"]) == 1
    assert "FAIL" in (tmp_path / "out" / "report.md").read_text(encoding="utf-8") and (tmp_path / "out" / "report.json").is_file()
    monkeypatch.setattr(cli, "run_all", lambda **kw: {"checks": [], "items": [], "failed": [], "not_run": [], "overall": "pass", "files": 0, "limits": []})
    assert cli.main(["--no-red-team"]) == 0


def test_an_item_whose_tests_fail_when_asked_to_run_fails_the_gate(tmp_path):
    write(tmp_path, "floormon/approvals/service.py", "x = 1\n")
    write(tmp_path, "tests/floormon/test_approvals.py", "def test_it():\n    assert False\n")
    write(tmp_path, "tests/floormon/test_approval_api.py", "def test_it():\n    assert True\n")
    items = checks.sec_items(tmp_path, run_tests=True)
    assert items[0]["tests_passed"] is False
