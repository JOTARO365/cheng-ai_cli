"""
tests/floormon/test_ai_service.py
---------------------------------
AI providers: saved settings, who may use them, the HTTP calls and the routes.
Local servers are a stand-in on this machine; cloud calls are intercepted.
Nothing leaves the machine.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_ai_service.py -q
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from fastapi.testclient import TestClient

from floormon.accounts import passwords
from floormon.accounts.repo import MemoryRepo
from floormon.accounts.service import AccountService
from floormon.ai import client, service
from floormon.ai.catalogue import SPECS
from floormon.server import ai_config, ai_status_cache, auth
from floormon.server.app import create_app
from floormon.server.run import _LabStore

ORIGIN = "http://127.0.0.1:8765"
KEY = "sk-test-only-0123456789abcdef"          # fake


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    """Never the owner's real keys, environment or saved provider."""
    monkeypatch.setenv("FM_SECRETS_DIR", str(tmp_path / "secrets"))
    for name in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY",
                 "OPENROUTER_API_KEY", "OLLAMA_HOST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FM_GOOGLE_CLIENT_FILE", str(tmp_path / "no-google.json"))
    monkeypatch.setattr(ai_config, "_ensure_secrets_dir",
                        lambda d: d.mkdir(parents=True, exist_ok=True))
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)
    ai_status_cache.invalidate(None)
    saved = auth._CURRENT_VERIFIER
    yield
    auth.inject_verifier(saved)


# ── a stand-in local LLM server ─────────────────────────────────────────────

class _Llm(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _reply(self, status: int, body, headers: dict | None = None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.server.seen.append(("GET", self.path, dict(self.headers), None))
        if self.server.mode == "redirect":
            return self._reply(302, {}, {"location": "http://example.com/"})
        if self.server.mode == "html":
            return self._reply(200, b"<html>")
        if self.path == "/api/tags":
            return self._reply(200, {"models": [{"name": "qwen2.5:3b"}, {"name": "llama3.2:1b"}]})
        if self.path == "/v1/models":
            return self._reply(200, {"data": [{"id": "local-model"}]})
        return self._reply(404, {})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        self.server.seen.append(("POST", self.path, dict(self.headers), body))
        if self.server.mode == "error":
            return self._reply(500, {"error": "boom secret-detail"})
        if self.server.mode == "empty":
            return self._reply(200, {"choices": [{"message": {"content": ""}}]})
        return self._reply(200, {
            "choices": [{"message": {"content": " พร้อมใช้งาน "}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3}})


@pytest.fixture
def llm():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Llm)
    server.seen, server.mode = [], "ok"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    server.url = f"http://127.0.0.1:{server.server_address[1]}"
    yield server
    server.shutdown()
    server.server_close()


# ── addresses ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("url", [
    "http://127.0.0.1:11434", "http://localhost:1234/v1", "http://192.168.1.50:8000/v1",
    "https://10.0.0.5/v1", "http://[::1]:11434",
])
def test_local_addresses_are_accepted(url):
    assert service.safe_local_url(url)


@pytest.mark.parametrize("url", [
    "http://8.8.8.8", "http://example.com", "http://169.254.169.254/latest",
    "http://0.0.0.0:11434", "ftp://127.0.0.1", "http://127.0.0.1@evil.example",
    "http://evil.example\\@127.0.0.1", "http://127.0.0.1:99999", "http://127.0.0.1/?x=1",
    "http://127.0.0.1/#a", "http://127.0.0.1 /v1", "http://224.0.0.1", "", None, 5,
    "http://gpu-box.local:1234", "http://" + "1" * 400,
])
def test_other_addresses_are_refused(url):
    assert not service.safe_local_url(url)


# ── saving ──────────────────────────────────────────────────────────────────

def test_a_key_is_saved_outside_the_page_and_never_shown(caplog):
    done = service.save("owner", "anthropic", api_key=f"  {KEY} ", model="claude-opus-5-5")
    assert done == {"set": "anthropic", "has_key": True, "key_removed": False,
                    "model": "claude-opus-5-5", "activated": True}
    assert ai_config.get_api_key("anthropic") == KEY
    shown = json.dumps(service.describe("owner"))
    assert KEY not in shown and "...cdef" in shown
    assert KEY not in caplog.text and "cdef" not in caplog.text


def test_empty_fields_keep_what_was_saved():
    service.save("owner", "openai", api_key=KEY, model="gpt-x")
    service.save("owner", "openai", activate=False)
    assert ai_config.get_api_key("openai") == KEY
    assert service.model_of(SPECS["openai"]) == "gpt-x"


def test_saving_without_activating_leaves_the_active_one():
    service.save("owner", "ollama", model="qwen2.5:3b")
    service.save("owner", "openai", api_key=KEY, activate=False)
    assert ai_config.get_active_provider_id() == "ollama"


@pytest.mark.parametrize("kwargs, code", [
    ({"api_key": "has space"}, "bad_key"), ({"api_key": "a\r\nb"}, "bad_key"),
    ({"api_key": "ก" * 5}, "bad_key"), ({"api_key": "x" * 600}, "bad_key"),
    ({"model": "m\nx"}, "bad_model"), ({"model": "x" * 300}, "bad_model"),
    ({"url": "http://127.0.0.1:1"}, "bad_url"), ({"api_key": 5}, "bad_request"),
])
def test_bad_values_are_refused(kwargs, code):
    with pytest.raises(service.AIError) as caught:
        service.save("owner", "anthropic", **kwargs)
    assert caught.value.code == code
    assert ai_config.get_api_key("anthropic") is None


def test_a_cloud_key_can_never_be_sent_elsewhere():
    service.save("owner", "openai", api_key=KEY)
    path = service._settings_path()
    path.write_text(json.dumps({"openai": {"base_url": "http://127.0.0.1:1"}}), encoding="utf-8")
    assert service.base_url(SPECS["openai"]) == "https://api.openai.com/v1"


def test_changing_a_local_address_forgets_its_key(llm):
    service.save("owner", "openai_local", url=f"{llm.url}/v1", api_key=KEY, model="m")
    done = service.save("owner", "openai_local", url=f"{llm.url}/v1/", activate=False)
    assert done["key_removed"] is False and ai_config.get_api_key("openai_local") == KEY
    done = service.save("owner", "openai_local", url="http://192.168.1.9:1234/v1", activate=False)
    assert done["key_removed"] is True and ai_config.get_api_key("openai_local") is None


def test_an_edited_settings_file_cannot_point_outside(tmp_path):
    service.save("owner", "ollama", model="m")
    service._settings_path().write_text(
        json.dumps({"ollama": {"base_url": "http://example.com", "model": "m"}}), encoding="utf-8")
    assert service.base_url(SPECS["ollama"]) == "http://127.0.0.1:11434"
    service._settings_path().write_text("broken", encoding="utf-8")
    assert service.base_url(SPECS["ollama"]) == "http://127.0.0.1:11434"


def test_remove_a_key():
    service.save("owner", "gemini", api_key=KEY)
    service.remove_key("owner", "gemini")
    assert ai_config.get_api_key("gemini") is None and ai_config.get_active_provider_id() is None


# ── who may ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("role, provider, allowed", [
    ("owner", "chatgpt_siwc", True), ("it_admin", "chatgpt_siwc", False),
    ("it_admin", "claude_cli", False), ("it_admin", "anthropic", True),
    ("it_admin", "ollama", True), ("it_staff", "ollama", False),
    ("dept_member", "anthropic", False),
])
def test_subscriptions_are_for_the_owner_only(role, provider, allowed):
    if allowed:
        service.save(role, provider)
    else:
        with pytest.raises(service.AIError) as caught:
            service.save(role, provider)
        assert caught.value.status == 403
        assert ai_config.get_active_provider_id() is None


def test_unknown_provider():
    with pytest.raises(service.AIError, match="unknown_provider"):
        service.save("owner", "../../x")


# ── local servers, end to end ───────────────────────────────────────────────

def test_ollama_lists_models_and_answers(llm):
    service.save("owner", "ollama", url=llm.url, model="qwen2.5:3b")
    assert service.test("ollama") == (True, "", {"models": ["qwen2.5:3b", "llama3.2:1b"]})
    answer = service.ask("it_admin", "สวัสดี")
    assert answer["text"] == "พร้อมใช้งาน" and answer["external"] is False
    assert answer["usage"] == {"in": 7, "out": 3}
    method, path, headers, body = llm.seen[-1]
    assert (method, path) == ("POST", "/v1/chat/completions")
    assert body == {"model": "qwen2.5:3b", "max_tokens": 2048,
                    "messages": [{"role": "user", "content": "สวัสดี"}]}
    assert "authorization" not in {k.lower() for k in headers}


def test_openai_compatible_server_with_a_key(llm):
    service.save("owner", "openai_local", url=f"{llm.url}/v1", model="local-model", api_key=KEY)
    assert service.test("openai_local")[2] == {"models": ["local-model"]}
    service.ask("owner")
    method, path, headers, body = llm.seen[-1]
    assert path == "/v1/chat/completions"
    assert {k.lower(): v for k, v in headers.items()}["authorization"] == f"Bearer {KEY}"
    assert body["messages"][0]["content"] == service.DEFAULT_PROMPT


@pytest.mark.parametrize("mode, code", [
    ("redirect", "request_refused"), ("html", "bad_response")])
def test_odd_replies_when_listing(llm, mode, code):
    service.save("owner", "ollama", url=llm.url)
    llm.mode = mode
    assert service.test("ollama") == (False, code, {})
    assert len(llm.seen) == 1                       # a redirect is not followed


@pytest.mark.parametrize("mode, code", [("error", "provider_error"), ("empty", "no_text")])
def test_odd_replies_when_asking(llm, mode, code, caplog):
    service.save("owner", "ollama", url=llm.url, model="m")
    llm.mode = mode
    with pytest.raises(service.AIError) as caught:
        service.ask("owner", "hi")
    assert caught.value.code == code and "secret-detail" not in caplog.text


def test_nothing_listening():
    service.save("owner", "ollama", url="http://127.0.0.1:9")
    assert service.test("ollama")[1] in ("unreachable", "timeout")


@pytest.mark.parametrize("setup, code", [
    ({}, "no_provider"),
    ({"provider": "ollama"}, "no_model"),
    ({"provider": "openai", "model": "m"}, "no_key"),
    ({"provider": "chatgpt_siwc"}, "ask_unsupported"),
])
def test_asking_without_a_complete_setup(setup, code):
    if setup:
        service.save("owner", setup["provider"], model=setup.get("model", ""))
    with pytest.raises(service.AIError) as caught:
        service.ask("owner", "hi")
    assert caught.value.code == code


def test_a_long_prompt_is_refused():
    service.save("owner", "ollama", model="m")
    with pytest.raises(service.AIError, match="prompt_too_long"):
        service.ask("owner", "x" * (service.PROMPT_MAX + 1))


# ── cloud calls (intercepted) ───────────────────────────────────────────────

class _Cloud:
    def __init__(self, monkeypatch, reply, status: int = 200):
        self.calls = []
        self.reply, self.status = reply, status
        monkeypatch.setattr(client.httpx, "get", self._send("GET"))
        monkeypatch.setattr(client.httpx, "post", self._send("POST"))

    def _send(self, method):
        def send(url, **kwargs):
            self.calls.append((method, url, kwargs))
            return httpx.Response(self.status, json=self.reply)
        return send


def test_claude_request(monkeypatch):
    service.save("owner", "anthropic", api_key=KEY)
    cloud = _Cloud(monkeypatch, {"content": [{"type": "thinking", "thinking": ""},
                                             {"type": "text", "text": "ok"}],
                                 "stop_reason": "end_turn",
                                 "usage": {"input_tokens": 4, "output_tokens": 1}})
    answer = service.ask("owner", "hi")
    assert answer["text"] == "ok" and answer["model"] == "claude-opus-5-5"
    (method, url, kwargs), = cloud.calls
    assert url == "https://api.anthropic.com/v1/messages" and method == "POST"
    headers, body = kwargs["headers"], kwargs["json"]
    assert headers["x-api-key"] == KEY and headers["anthropic-version"] == "2026-10-21"
    assert body["fallbacks"] == "default"
    assert headers["anthropic-beta"] == "server-side-fallback-2026-07-01"
    assert "temperature" not in body and "thinking" not in body
    assert kwargs["follow_redirects"] is False and kwargs["trust_env"] is True


def test_claude_model_without_fallback_and_a_refusal(monkeypatch):
    service.save("owner", "anthropic", api_key=KEY, model="claude-haiku-5-5")
    cloud = _Cloud(monkeypatch, {"content": [], "stop_reason": "refusal"})
    with pytest.raises(service.AIError, match="refused"):
        service.ask("owner", "hi")
    assert "fallbacks" not in cloud.calls[0][2]["json"]
    assert "anthropic-beta" not in cloud.calls[0][2]["headers"]


def test_gemini_keeps_the_key_out_of_the_address(monkeypatch):
    service.save("owner", "gemini", api_key=KEY, model="gemini-test")
    cloud = _Cloud(monkeypatch, {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]})
    assert service.ask("owner", "hi")["text"] == "ok"
    method, url, kwargs = cloud.calls[0]
    assert url.endswith("/models/gemini-test:generateContent") and KEY not in url
    assert kwargs["headers"] == {"x-goog-api-key": KEY}


def test_gemini_model_name_cannot_change_the_address(monkeypatch):
    service.save("owner", "gemini", api_key=KEY, model="x/../../evil?a=1")
    cloud = _Cloud(monkeypatch, {})
    with pytest.raises(service.AIError, match="bad_model"):
        service.ask("owner", "hi")
    assert not cloud.calls


@pytest.mark.parametrize("provider, limit_field", [
    ("openai", "max_completion_tokens"), ("deepseek", "max_tokens")])
def test_openai_style_requests(monkeypatch, provider, limit_field):
    service.save("owner", provider, api_key=KEY, model="m1")
    cloud = _Cloud(monkeypatch, {"choices": [{"message": {"content": "ok"}}]})
    assert service.ask("owner", "hi")["text"] == "ok"
    method, url, kwargs = cloud.calls[0]
    assert url == SPECS[provider].base_url + "/chat/completions"
    assert limit_field in kwargs["json"] and "temperature" not in kwargs["json"]


@pytest.mark.parametrize("provider, reply, names", [
    ("anthropic", {"data": [{"id": "claude-a"}]}, ["claude-a"]),
    ("openai", {"data": [{"id": "gpt-a"}]}, ["gpt-a"]),
    ("gemini", {"models": [
        {"name": "models/gemini-a", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/embed", "supportedGenerationMethods": ["embedContent"]}]}, ["gemini-a"]),
])
def test_model_lists(monkeypatch, provider, reply, names):
    service.save("owner", provider, api_key=KEY)
    cloud = _Cloud(monkeypatch, reply)
    assert service.test(provider) == (True, "", {"models": names})
    assert KEY not in cloud.calls[0][1]


@pytest.mark.parametrize("status, code", [
    (401, "auth_failed"), (403, "forbidden_by_provider"), (404, "not_found"),
    (429, "rate_limited"), (402, "billing"), (400, "request_refused"), (503, "provider_error")])
def test_provider_errors_become_codes(monkeypatch, status, code):
    service.save("owner", "openai", api_key=KEY)
    _Cloud(monkeypatch, {"error": {"message": "detail " + KEY}}, status)
    assert service.test("openai") == (False, code, {})


def test_timeouts_and_network_errors(monkeypatch):
    service.save("owner", "openai", api_key=KEY)

    def slow(*a, **k):
        raise httpx.ReadTimeout("slow")

    monkeypatch.setattr(client.httpx, "get", slow)
    assert service.test("openai")[1] == "timeout"

    def down(*a, **k):
        raise httpx.ConnectError("no route " + KEY)

    monkeypatch.setattr(client.httpx, "get", down)
    assert service.test("openai")[1] == "unreachable"


# ── routes ──────────────────────────────────────────────────────────────────

def _app(roles=("owner", "it_admin", "it_staff")):
    accounts = AccountService(MemoryRepo())
    boss = accounts.create_first_owner("boss", "Boss", "owner-test-pass-71")
    for name, role in (("ada", "it_admin"), ("sam", "it_staff")):
        accounts.create_user(boss, username=name, name=name, role=role, dept="it",
                             password="staff-test-pass-54")
        accounts.repo.update_user(name, must_change=False)
    store = _LabStore()
    app = create_app(store=store, floor_data={}, accounts=accounts, monitoring=True,
                     public_base_url=ORIGIN, allowed_origins=frozenset({ORIGIN}))

    def signed(name: str) -> TestClient:
        c = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000),
                       headers={"origin": ORIGIN})
        password = "owner-test-pass-71" if name == "boss" else "staff-test-pass-54"
        assert c.post("/api/v1/auth/login",
                      json={"username": name, "password": password}).status_code == 200
        return c

    return signed, store


def test_set_up_test_and_ask_over_http(llm):
    signed, store = _app()
    admin = signed("ada")
    assert admin.post("/api/v1/ai/provider", json={
        "id": "ollama", "base_url": llm.url, "model": "qwen2.5:3b", "activate": False}).status_code == 200
    assert admin.get("/api/v1/ai/status").json()["data"]["provider"] is None
    tested = admin.post("/api/v1/ai/provider/test", json={"id": "ollama"}).json()["data"]
    assert tested["ok"] and tested["models"] == ["qwen2.5:3b", "llama3.2:1b"]
    assert admin.post("/api/v1/ai/ask", json={}).json()["error"]["code"] == "no_provider"
    admin.post("/api/v1/ai/provider", json={"id": "ollama"})
    reply = admin.post("/api/v1/ai/ask", json={"prompt": "ความลับของบริษัท"})
    assert reply.json()["data"]["text"] == "พร้อมใช้งาน"
    assert admin.get("/api/v1/ai/status").json()["data"] == {"provider": "ollama",
                                                             "state": "connected"}
    # the same setting serves the owner
    assert signed("boss").post("/api/v1/ai/ask", json={}).status_code == 200
    log = json.dumps([[e.action, e.detail] for e in store.list_audit(50)], ensure_ascii=False)
    for action in ("ai_provider_set", "ai_provider_test", "ai_ask"):
        assert action in log
    assert "ความลับ" not in log


def test_keys_are_never_returned_or_logged(caplog):
    signed, store = _app()
    admin = signed("ada")
    reply = admin.post("/api/v1/ai/provider", json={"id": "anthropic", "api_key": KEY})
    assert reply.status_code == 200
    listed = admin.get("/api/v1/ai/providers")
    for text in (reply.text, listed.text, caplog.text,
                 json.dumps([e.detail for e in store.list_audit(50)])):
        assert KEY not in text
    row = {r["id"]: r for r in listed.json()["data"]["providers"]}
    assert row["anthropic"]["configured"] and row["anthropic"]["allowed"]
    assert row["chatgpt_siwc"]["allowed"] is False
    assert admin.post("/api/v1/ai/provider/remove", json={"id": "anthropic"}).status_code == 200
    assert ai_config.get_api_key("anthropic") is None


def test_an_it_admin_cannot_touch_subscriptions():
    signed, _ = _app()
    admin = signed("ada")
    for path, body in (("/api/v1/ai/provider", {"id": "chatgpt_siwc"}),
                       ("/api/v1/ai/provider/remove", {"id": "chatgpt_siwc"}),
                       ("/api/v1/ai/provider/test", {"id": "claude_cli"}),
                       ("/api/v1/ai/claude/login/start", {}),
                       ("/api/v1/ai/claude/login/finish", {"code": "x"})):
        assert admin.post(path, json=body).status_code == 403, path
    assert admin.get("/api/v1/ai/chatgpt/login/start").status_code == 403
    assert signed("boss").get("/api/v1/ai/chatgpt/login/start").status_code == 200


def test_the_owner_activating_a_subscription_does_not_share_it():
    signed, _ = _app()
    assert signed("boss").post("/api/v1/ai/provider",
                               json={"id": "chatgpt_siwc"}).status_code == 200
    reply = signed("ada").post("/api/v1/ai/ask", json={})
    assert reply.status_code == 403 and reply.json()["error"]["code"] == "owner_only"


def test_staff_cannot_use_the_ai_settings():
    signed, _ = _app()
    staff = signed("sam")
    assert staff.get("/api/v1/ai/providers").status_code == 403
    for path in ("/api/v1/ai/provider", "/api/v1/ai/ask", "/api/v1/ai/provider/remove"):
        assert staff.post(path, json={"id": "ollama"}).status_code == 403, path


@pytest.mark.parametrize("headers", [{}, {"origin": "http://evil.example"}])
def test_writes_need_an_allowed_origin(headers):
    signed, _ = _app()
    admin = signed("ada")
    admin.headers.pop("origin")
    for path in ("/api/v1/ai/provider", "/api/v1/ai/ask", "/api/v1/ai/provider/remove",
                 "/api/v1/ai/provider/test"):
        assert admin.post(path, json={"id": "ollama"}, headers=headers).status_code == 403, path
    assert ai_config.get_active_provider_id() is None

@pytest.mark.parametrize("provider, where", [
    ("anthropic", lambda b: b["output_config"]["effort"]),
    ("openai", lambda b: b["reasoning_effort"]),
    ("gemini", lambda b: b["generationConfig"]["thinkingConfig"]["thinkingLevel"]),
    ("deepseek", lambda b: b["reasoning_effort"]),
    ("ollama", lambda b: b["reasoning_effort"]),
])
def test_effort_goes_out_in_each_providers_own_words(monkeypatch, provider, where):
    from floormon.ai import client
    from floormon.ai.catalogue import SPECS
    seen = []

    def fake(method, spec, url, headers, json=None, **kw):
        seen.append(json)
        return {"content": [{"type": "text", "text": "ok"}], "candidates": [{"content": {"parts": [{"text": "ok"}]}}],
                "choices": [{"message": {"content": "ok"}}]}

    monkeypatch.setattr(client, "_call", fake)
    talk = [{"role": "user", "content": "q"}]
    client.ask(SPECS[provider], "k", "http://127.0.0.1:1", "m", talk, effort="high")
    client.ask(SPECS[provider], "k", "http://127.0.0.1:1", "m", talk)
    assert where(seen[0]) == "high"
    with pytest.raises(KeyError):
        where(seen[1])

def test_the_effort_is_saved_checked_and_can_be_given_back_to_the_provider():
    spec = service.spec_of("deepseek")
    service.save("owner", "deepseek", api_key=KEY, model="m", effort="max")
    assert service.effort_of(spec) == "max"
    service.save("owner", "deepseek", model="m2")                    # left as it was
    assert service.effort_of(spec) == "max"
    with pytest.raises(service.AIError, match="bad_effort"):
        service.save("owner", "deepseek", effort="medium")           # not one it documents
    service.save("owner", "deepseek", effort="default")
    assert service.effort_of(spec) == ""

