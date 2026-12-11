"""Scanning the company's own code: what is found, what may leave, who may ask."""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from floormon.secscan import code
from floormon.secscan.service import SecScan
from floormon.server.secscan_api import create_router
from tests.floormon.test_secscan import FakeAI, Verifier, Work, sources

PASSWORD = "Zx9!factory-db"


def company(tmp_path):
    root = tmp_path / "web"
    (root / "config").mkdir(parents=True)
    (root / "node_modules" / "lib").mkdir(parents=True)
    (root / "login.php").write_text(
        "<?php\n$q = \"SELECT * FROM users WHERE name='\" . $_POST['name'] . \"'\";\n"
        f"$db = new mysqli('localhost', 'root', '{PASSWORD}');\n", encoding="utf-8")
    (root / "config" / "db.php").write_text(f"<?php\ndefine('DB_PASSWORD', '{PASSWORD}');\n", encoding="utf-8")
    (root / ".env").write_text(f"DB_PASSWORD={PASSWORD}\n", encoding="utf-8")
    (root / "server.pem").write_text("x", encoding="utf-8")
    (root / "old.bak").write_bytes(b"x" * 10)
    (root / "node_modules" / "lib" / "login.js").write_text(f"password = '{PASSWORD}'", encoding="utf-8")
    return root


def book(tmp_path, root):
    kept = code.CodeBook(tmp_path / "folders.json", forbidden=[])
    kept.add("shop", str(root))
    return kept


def test_what_the_system_finds_by_itself(tmp_path):
    found, files, counts, missed = code.look(book(tmp_path, company(tmp_path)).listed())
    assert {(f["code"], f["where"]) for f in found} == {
        ("code_secret", "shop/config/db.php:2"), ("code_secret", "shop/login.php:3"),("config_secret", "shop/.env:1"),
        ("code_key", "shop/server.pem"), ("db_copy", "shop/old.bak")}
    assert counts == {1: 5} and not missed                              # the library folder is not entered
    sent = code.payload(files)
    assert PASSWORD not in sent and "[secret]" in sent and ".env" not in sent and "node_modules" not in sent
    assert "shop/login.php" in sent and "2: $q" in sent


@pytest.mark.parametrize("line", [
    f'password = "{PASSWORD}"', f"'pwd' => '{PASSWORD}'", f'"Server=x;Password={PASSWORD};"',
    f"url = 'postgres://app:{PASSWORD}@db/shop'", f"ldap_bind($c, 'svc', '{PASSWORD}')",
    "key = 'AKIAABCDEFGHIJKLMNOP'"])
def test_secrets_are_masked_before_sending(line):
    safe, hidden = code.mask(line, False)
    assert PASSWORD not in safe and "AKIAABCDEFGHIJKLMNOP" not in safe and hidden


@pytest.mark.parametrize("line", [
    'password = $_POST["password"]', '<input type="password" name="password">', 'password: "Password",',
    '"password": "รหัสผ่าน"', "pwd = '<your password>'", 'passwordField = "txtPassword"', "token = get_token()"])
def test_labels_and_blanks_are_not_called_secrets(line):
    assert not code._secrets(line, False)


@pytest.mark.parametrize("path", ["", "relative/folder", "C:\\", "C:\\no\\such\\folder\\here"])
def test_a_folder_that_may_not_be_read_is_refused(tmp_path, path):
    with pytest.raises(code.CodeError):
        code.CodeBook(None, forbidden=[]).add("x", path)


def test_a_folder_that_became_forbidden_is_not_read(tmp_path):
    root = company(tmp_path)
    book(tmp_path, root)
    later = code.CodeBook(tmp_path / "folders.json", forbidden=[(str(root), "inside")])
    assert later.usable() == ([], True)


class CodeAI(FakeAI):
    def converse_with(self, role, provider, messages, system, data_class):
        self.sent.append((provider, data_class, messages[0]["content"]))
        if data_class == "security_facts":
            return {"text": "[]"}
        if "Points:" in messages[0]["content"]:
            return {"text": "[1]"}
        return {"text": json.dumps([{"file": "shop/login.php", "line": 2, "title": "t", "check": "c"},
                                    {"file": "shop/login.php", "line": 999, "title": "no such line"},
                                    {"file": "elsewhere.php", "line": 1, "title": "no such file"}])}


def test_the_ai_reads_the_code_and_only_real_places_are_kept(tmp_path, monkeypatch):
    monkeypatch.setenv("FM_AI", "on")
    ai = CodeAI()
    scan = SecScan(sources(), None, ai, code=book(tmp_path, company(tmp_path)))
    shown = scan.preview(["code"])
    assert shown["code"]["total"] == 5 and shown["code"]["files"][0]["path"] == "shop/login.php"
    result = scan.run("owner", ["code"], "ollama", shown["hash"])          # on this machine: no leave needed
    assert [r["where"] for r in result["maybe"]] == ["shop/login.php:2"] and result["maybe"][0]["private"]
    assert result["code_ai"] == {"used": True, "reason": "", "files": 2, "total": 5, "cut": 0}
    assert all(r["private"] for r in result["sure"]) and len(result["sure"]) == 5
    assert not any(PASSWORD in text for _, _, text in ai.sent)


@pytest.mark.parametrize("role, allow, files", [
    ("owner", [], 0), ("owner", [1], 2), ("it_admin", [1], 0), ("owner", "1", 0), ("owner", [2], 0)])
def test_code_leaves_the_company_only_on_the_owners_word(tmp_path, monkeypatch, role, allow, files):
    monkeypatch.setenv("FM_AI", "on")
    ai = CodeAI()
    scan = SecScan(sources(), None, ai, code=book(tmp_path, company(tmp_path)))
    result = scan.run(role, ["code"], "anthropic", scan.preview(["code"])["hash"], allow)
    assert result["code_ai"]["files"] == files
    assert sum(c == "company_code" for _, c, _ in ai.sent) == (2 if files else 0)
    assert result["code_ai"]["reason"] == ("" if files else "code_not_allowed")


def test_code_changed_after_it_was_shown_is_not_sent(tmp_path, monkeypatch):
    monkeypatch.setenv("FM_AI", "on")
    root = company(tmp_path)
    scan = SecScan(sources(), None, CodeAI(), code=book(tmp_path, root))
    seen = scan.preview(["code"])["hash"]
    (root / "login.php").write_text("<?php echo $_GET['x'];\n", encoding="utf-8")
    with pytest.raises(Exception, match="facts_changed"):
        scan.run("owner", ["code"], "ollama", seen)


def test_only_the_owner_adds_and_removes_folders(tmp_path):
    root = company(tmp_path)
    kept = code.CodeBook(None, forbidden=[])
    for role, status in (("it_admin", 403), ("owner", 201)):
        app = FastAPI()
        app.include_router(create_router(scan=SecScan(sources(), None, FakeAI(), code=kept), work=Work(),
                                         verifier=Verifier(role), allowed_origins=frozenset({"http://127.0.0.1"})))
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000),
                        headers={"origin": "http://127.0.0.1"}) as c:
            made = c.post("/api/v1/secscan/folders", json={"name": "shop", "path": str(root)})
            assert made.status_code == status, made.text
            if role == "owner":
                assert c.get("/api/v1/secscan").json()["data"]["folders"][0]["name"] == "shop"
                assert c.post("/api/v1/secscan/folders/remove", json={"id": 1}).status_code == 200
            else:
                assert c.post("/api/v1/secscan/folders/remove", json={"id": 1}).status_code == 403
    assert kept.listed() == []


@pytest.mark.parametrize("text", [
    'if ($password == "Hidden9plain") {', "if (pass === 'Hidden9plain')", "$db_pass = 'Pa$$w0rdHidden9'", "'pwd' => 'my longHidden9 pass'",
    "$password = 'รหัสลับHidden9ของฉัน'", 'password: str = "Hidden9plain"', "const password: string = 'Hidden9plain'",
    'pymysql.connect("db", "app", "Hidden9plain")', 'new SqlCredential("sa", "Hidden9plain")', 'ConvertTo-SecureString "Hidden9plain" -AsPlainText',
    r"net use \\srv\share Hidden9plain /user:x", "sqlcmd -S s -U sa -P Hidden9plain", "curl -u admin:Hidden9plain http://x",
    "CREATE USER a IDENTIFIED BY 'Hidden9plain';", "INSERT INTO users(username,password) VALUES('admin','Hidden9plain');",
    "os.getenv('DB_PASSWORD', 'Hidden9plain')", "const p = process.env.PASS || 'Hidden9plain'", "$pw = 'Hidden9plain';",
    "$hashSalt = 'Hidden9plain';", 'putenv("DB_PASS=Hidden9plain");', "$h = 'Authorization: Basic Hidden9plain';",
    "$db = new mysqli(\n  'localhost',\n  'root',\n  'Hidden9plain'\n);", "$dbPassword = <<<EOT\nHidden9plain\nEOT;",
    "$password = @'\nHidden9plain\n'@", "x" * 590 + " $DB_PASS = 'Hidden9plain';",
    'new mysqli("h", "u", "Hidden9!abc password=Hidden9plain;tail")'])
def test_ways_a_password_is_written_are_all_masked(text):
    sent = "\n".join(safe[:600] for safe, _ in code.mask_lines(text.split("\n")))
    assert "Hidden9" not in sent, sent


def test_the_statement_to_be_reviewed_stays_readable():
    lines = ["$q = \"SELECT * FROM users WHERE name='\" . $_POST['username'] . \"' AND password='\" . md5($_POST['password']) . \"'\";",
             "header('Location: login.php');"]
    sent = "\n".join(safe for safe, _ in code.mask_lines(lines))
    assert sent == "\n".join(lines)


def test_what_hides_in_build_folders_and_odd_names_is_still_found(tmp_path):
    root = tmp_path / "r"
    for folder in (".ssh", "bin"):
        (root / folder).mkdir(parents=True)
    (root / ".ssh" / "id_rsa").write_text("x", encoding="utf-8")
    (root / "bin" / "old.bak").write_text("x", encoding="utf-8")
    (root / "id_ed25519").write_text("x", encoding="utf-8")
    (root / "db.inc").write_text("<?php $db = new mysqli('h', 'root', 'Hidden9plain');", encoding="utf-8")
    found, _, _, missed = code.look(book(tmp_path, root).listed())
    assert {f["where"] for f in found} == {"shop/.ssh/id_rsa", "shop/bin/old.bak", "shop/id_ed25519", "shop/db.inc:1"}
    assert not missed
    (root / "long.js").write_text("var a = '" + "x" * 5000 + "';", encoding="utf-8")
    assert code.look(code.CodeBook(tmp_path / "folders.json", forbidden=[]).listed())[3] is True


def test_a_folder_number_is_not_used_again(tmp_path):
    first, second = company(tmp_path / "a"), company(tmp_path / "b")
    kept = book(tmp_path, first)
    kept.remove(1)
    assert code.CodeBook(tmp_path / "folders.json", forbidden=[]).add("other", str(second))["id"] == 2


def test_a_local_model_on_another_machine_needs_the_owners_word(tmp_path, monkeypatch):
    monkeypatch.setenv("FM_AI", "on")
    ai = CodeAI()
    ai.base_url = lambda spec: "http://192.168.1.50:11434"
    scan = SecScan(sources(), None, ai, code=book(tmp_path, company(tmp_path)))
    assert next(m for m in scan.models("owner") if m["id"] == "ollama")["external"] is True
    result = scan.run("owner", ["code"], "ollama", scan.preview(["code"])["hash"], [])
    assert result["code_ai"]["reason"] == "code_not_allowed" and not any(c == "company_code" for _, c, _ in ai.sent)


def test_a_ticket_says_nothing_about_a_weakness_in_code(tmp_path, monkeypatch):
    monkeypatch.setenv("FM_AI", "on")
    work, ai = Work(), CodeAI()
    app = FastAPI()
    app.include_router(create_router(scan=SecScan(sources(), None, ai, code=book(tmp_path, company(tmp_path))), work=work,
                                     verifier=Verifier("owner"), allowed_origins=frozenset({"http://127.0.0.1"})))
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers={"origin": "http://127.0.0.1"}) as c:
        seen = c.post("/api/v1/secscan/preview", json={"scopes": ["code"]}).json()["data"]
        ran = c.post("/api/v1/secscan/run", json={"scopes": ["code"], "provider": "ollama", "hash": seen["hash"]}).json()["data"]
        made = c.post("/api/v1/secscan/ticket", json={"at": ran["at"], "list": "maybe", "index": 0, "title": "look at login.php line 2"})
    assert made.status_code in (200, 201), made.text
    text = json.dumps(work.__dict__, default=str)
    assert "login.php" not in text and "a finding in company code" in text
