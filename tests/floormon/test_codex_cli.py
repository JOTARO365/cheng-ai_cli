"""
tests/floormon/test_codex_cli.py
--------------------------------
The Codex CLI as a provider: how it is started, what is refused, and that only
the owner can ask it.  A small stand-in program plays Codex; nothing is sent.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_codex_cli.py -q
"""
from __future__ import annotations

import json
import sys

import pytest
from fastapi.testclient import TestClient

from floormon.accounts import passwords
from floormon.accounts.repo import MemoryRepo
from floormon.accounts.service import AccountService
from floormon.ai import codex_cli, service
from floormon.server import ai_config, auth
from floormon.server.app import create_app
from floormon.server.run import _LabStore

ORIGIN = "http://127.0.0.1:8765"

STAND_IN = r'''
import json, os, sys, time
from pathlib import Path
here = Path(__file__).parent
mode = (here / "mode").read_text() if (here / "mode").exists() else "ok"
args = sys.argv[1:]
if args[:2] == ["login", "status"]:
    print("Logged in using ChatGPT" if mode != "signed_out" else "Not logged in", file=sys.stderr)
    sys.exit(0 if mode != "signed_out" else 1)
prompt = sys.stdin.buffer.read().decode("utf-8")
(here / "seen.json").write_text(json.dumps(
    {"args": args, "prompt": prompt, "env": sorted(os.environ), "cwd": os.getcwd(),
     "files": sorted(os.listdir("."))}), encoding="utf-8")
if mode == "slow":
    time.sleep(30)
if mode == "limit":
    print(json.dumps({"type": "turn.failed", "error": {"message": "usage limit reached"}}))
    sys.exit(1)
if mode == "tool":
    print(json.dumps({"type": "item.completed", "item": {"type": "command_execution", "command": "dir"}}))
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "x"}}))
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 7, "output_tokens": 3}}))
if mode != "silent":
    Path(args[args.index("-o") + 1]).write_text("" if mode == "empty" else "คำตอบจากตัวแทน", encoding="utf-8")
'''


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("FM_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.setenv("FM_GOOGLE_CLIENT_FILE", str(tmp_path / "no-google.json"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    monkeypatch.setattr(ai_config, "_ensure_secrets_dir",
                        lambda d: d.mkdir(parents=True, exist_ok=True))
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)
    saved = auth._CURRENT_VERIFIER
    yield
    auth.inject_verifier(saved)


@pytest.fixture
def codex(monkeypatch, tmp_path):
    folder = tmp_path / "stand-in"
    folder.mkdir()
    (folder / "codex.py").write_text(STAND_IN, encoding="utf-8")
    monkeypatch.setattr(codex_cli, "_launcher",
                        lambda: [sys.executable, str(folder / "codex.py")])

    class Handle:
        def mode(self, value):
            (folder / "mode").write_text(value)

        def seen(self):
            return json.loads((folder / "seen.json").read_text(encoding="utf-8"))

        def ran(self):
            return (folder / "seen.json").exists()

    return Handle()


TALK = [{"role": "user", "content": "สถานะเป็นอย่างไร"}]


def test_it_answers(codex):
    text, usage = codex_cli.ask(TALK, "rules")
    assert text == "คำตอบจากตัวแทน" and usage == {"in": 7, "out": 3}


def test_how_it_is_started(codex, monkeypatch):
    monkeypatch.setenv("FM_SECRET_THING", "x")
    monkeypatch.setenv("SOME_API_KEY", "x")
    monkeypatch.setenv("DB_PASSWORD", "x")
    codex_cli.ask(TALK, "rules")
    seen = codex.seen()
    args = seen["args"]
    assert args[0] == "exec" and args[-1] == "-"
    for flag in ("--ephemeral", "--ignore-user-config", "--ignore-rules", "--json"):
        assert flag in args
    assert args[args.index("--sandbox") + 1] == "read-only"
    assert 'approval_policy="never"' in args and 'web_search="disabled"' in args
    disabled = {args[i + 1] for i, a in enumerate(args) if a == "--disable"}
    assert {"shell_tool", "unified_exec", "view_image", "apps", "plugins", "browser_use",
            "computer_use", "multi_agent", "hooks", "in_app_local_automation"} <= disabled
    assert "--model" not in args and "--dangerously-bypass-approvals-and-sandbox" not in args
    assert not any("สถานะ" in a or "rules" == a for a in args)      # never in argv
    assert "rules" in seen["prompt"] and "สถานะเป็นอย่างไร" in seen["prompt"]
    assert not {"FM_SECRET_THING", "SOME_API_KEY", "DB_PASSWORD", "FM_SECRETS_DIR"} & set(seen["env"])
    assert seen["files"] == [] and "fm-codex-ask-" in seen["cwd"]       # empty scratch folder


def test_a_chosen_model_is_passed(codex):
    codex_cli.ask(TALK, "", "some-model")
    args = codex.seen()["args"]
    assert args[args.index("--model") + 1] == "some-model"


@pytest.mark.parametrize("mode, code", [
    ("tool", "tool_attempt"), ("limit", "usage_limit"), ("empty", "no_text"),
    ("silent", "provider_error"),
])
def test_bad_runs(codex, mode, code):
    codex.mode(mode)
    with pytest.raises(codex_cli.CodexError, match=code):
        codex_cli.ask(TALK)


def test_a_slow_run_is_stopped(codex):
    codex.mode("slow")
    with pytest.raises(codex_cli.CodexError, match="timeout"):
        codex_cli.ask(TALK, timeout_sec=1.5)


def test_not_installed(monkeypatch):
    monkeypatch.setattr(codex_cli, "_launcher", lambda: None)
    assert codex_cli.state() == "not_installed" and codex_cli.looks_ready() is False
    with pytest.raises(codex_cli.CodexError, match="not_installed"):
        codex_cli.ask(TALK)


def test_sign_in_state(codex):
    assert codex_cli.state() == "connected"
    codex.mode("signed_out")
    assert codex_cli.state() == "not_logged_in"
    assert not codex.ran()                       # checking asks nothing of the model


def test_ready_needs_a_sign_in_file(codex, tmp_path):
    assert codex_cli.looks_ready() is False
    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "auth.json").write_text("{}")
    assert codex_cli.looks_ready() is True


def test_events_that_only_talk_are_fine():
    lines = [json.dumps({"item": {"type": t}}) for t in ("reasoning", "agent_message", "error")]
    assert codex_cli.read_events("\n".join(lines + ["noise", "[1]"]))[0] == []
    for kind in ("command_execution", "file_change", "mcp_tool_call", "web_search", "new_kind"):
        assert codex_cli.read_events(json.dumps({"item": {"type": kind}}))[0] == [kind]


# ── who may use it ──────────────────────────────────────────────────────────

def _app():
    accounts = AccountService(MemoryRepo())
    boss = accounts.create_first_owner("boss", "Boss", "owner-test-pass-71")
    for name, role in (("ada", "it_admin"), ("sam", "it_staff")):
        accounts.create_user(boss, username=name, name=name, role=role, dept="it",
                             password="staff-test-pass-54")
        accounts.repo.update_user(name, must_change=False)
    app = create_app(store=_LabStore(), accounts=accounts, monitoring=True,
                     public_base_url=ORIGIN, allowed_origins=frozenset({ORIGIN}))

    def signed(name):
        c = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000),
                       headers={"origin": ORIGIN})
        password = "owner-test-pass-71" if name == "boss" else "staff-test-pass-54"
        assert c.post("/api/v1/auth/login",
                      json={"username": name, "password": password}).status_code == 200
        return c

    return signed


QUESTION = {"messages": TALK}


def test_the_owner_activates_and_asks_it(codex):
    signed = _app()
    boss = signed("boss")
    assert boss.post("/api/v1/ai/provider/test", json={"id": "codex_cli"}).json()["data"]["ok"]
    assert boss.post("/api/v1/ai/provider", json={"id": "codex_cli"}).status_code == 200
    assert boss.get("/api/v1/assistant").json()["data"] == {
        "available": True, "reason": "", "provider": "codex_cli", "model": "default",
        "external": True}
    data = boss.post("/api/v1/assistant/ask", json=QUESTION).json()["data"]
    assert data["text"] == "คำตอบจากตัวแทน" and data["external"] is True
    assert boss.post("/api/v1/ai/ask", json={}).status_code == 200      # the test box too


@pytest.mark.parametrize("name", ["ada", "sam"])
def test_nobody_else_can_ask_it(codex, name):
    signed = _app()
    assert signed("boss").post("/api/v1/ai/provider", json={"id": "codex_cli"}).status_code == 200
    other = signed(name)
    assert other.get("/api/v1/assistant").json()["data"] == {"available": False,
                                                             "reason": "owner_only"}
    reply = other.post("/api/v1/assistant/ask", json=QUESTION)
    assert reply.status_code == 403 and reply.json()["error"]["code"] == "owner_only"
    if name == "ada":
        for path in ("/api/v1/ai/ask", "/api/v1/ai/provider", "/api/v1/ai/provider/test"):
            assert other.post(path, json={"id": "codex_cli"}).status_code == 403, path
    assert not codex.ran()


def test_a_failure_reaches_the_page_as_a_code(codex):
    signed = _app()
    boss = signed("boss")
    boss.post("/api/v1/ai/provider", json={"id": "codex_cli"})
    codex.mode("tool")
    reply = boss.post("/api/v1/assistant/ask", json=QUESTION)
    assert reply.status_code == 502 and reply.json()["error"]["code"] == "tool_attempt"


def test_the_older_program_ignores_it(codex, monkeypatch):
    from ai.providers import get_provider
    service.save("owner", "codex_cli")
    monkeypatch.setenv("FM_LLM_PROVIDER", "ollama")
    with pytest.raises(ValueError, match="ollama provider requires"):
        get_provider(None)

def test_its_models_and_efforts(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    assert codex_cli.models() == ([], {})
    (tmp_path / "models_cache.json").write_text(json.dumps({"models": [
        {"slug": "a", "visibility": "list",
         "supported_reasoning_levels": [{"effort": "low"}, {"effort": "ultra"}]},
        {"slug": "b", "visibility": "hide"}]}), encoding="utf-8")
    assert codex_cli.models() == (["a"], {"a": ["low"]})


def test_the_chosen_effort_is_used(codex):
    codex_cli.ask(TALK, "", "some-model", effort="high")
    assert 'model_reasoning_effort="high"' in codex.seen()["args"]

