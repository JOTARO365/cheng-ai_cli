"""Tests for floormon.server.tunnel_gate — the access-key gate used when the demo
is exposed through a temporary tunnel (FM_TUNNEL_TOKEN).

When the gate is on:
  * no key            -> HTTP 403 / WebSocket refused
  * ?k=<key> once     -> 303 to the same URL without k + HttpOnly cookie
  * cookie with key   -> request passes
  * write methods     -> 403 read_only_demo, even with the key (public link = look only)
"""
import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from floormon.server.tunnel_gate import TunnelGateMiddleware, COOKIE_NAME, check_token_strength

TOKEN = "t" * 40


def _client() -> TestClient:
    app = FastAPI()

    @app.get("/x")
    def get_x():
        return {"ok": True}

    @app.post("/x")
    def post_x():
        return {"ok": True}

    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        await sock.accept()
        await sock.send_text("hi")
        await sock.close()

    app.add_middleware(TunnelGateMiddleware, token=TOKEN)
    return TestClient(app, follow_redirects=False)


def test_no_key_is_refused():
    r = _client().get("/x")
    assert r.status_code == 403


def test_wrong_cookie_is_refused():
    r = _client().get("/x", headers={"cookie": f"{COOKIE_NAME}=nope"})
    assert r.status_code == 403


def test_key_in_query_sets_cookie_and_redirects_without_key():
    r = _client().get(f"/x?a=1&k={TOKEN}")
    assert r.status_code == 303
    assert r.headers["location"] == "/x?a=1"
    cookie = r.headers["set-cookie"]
    assert f"{COOKIE_NAME}={TOKEN}" in cookie
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie.replace("Strict", "strict")


@pytest.mark.parametrize("path", ["//evil.example/x", "///evil.example", "//", "/a//b"])
def test_redirect_after_key_never_leaves_the_site(path):
    """FX-90f: a path that starts with // would make the Location a link to another host."""
    # A full URL, so that the client does not read "//host" as a different host.
    r = _client().get("http://testserver" + path, params={"k": TOKEN})
    assert r.status_code == 303
    location = r.headers["location"]
    assert location.startswith("/") and not location.startswith("//")


def test_wrong_key_in_query_is_refused():
    r = _client().get("/x?k=wrong")
    assert r.status_code == 403
    assert "set-cookie" not in r.headers


def test_cookie_with_key_passes():
    r = _client().get("/x", headers={"cookie": f"{COOKIE_NAME}={TOKEN}"})
    assert r.status_code == 200 and r.json() == {"ok": True}


def test_write_is_blocked_even_with_key():
    r = _client().post("/x", headers={"cookie": f"{COOKIE_NAME}={TOKEN}"})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "read_only_demo"


def test_websocket_without_key_is_refused():
    with pytest.raises(WebSocketDisconnect):
        with _client().websocket_connect("/ws") as s:
            s.receive_text()


def test_websocket_with_key_cookie_passes():
    with _client().websocket_connect("/ws", headers={"cookie": f"{COOKIE_NAME}={TOKEN}"}) as s:
        assert s.receive_text() == "hi"


@pytest.mark.parametrize("bad", ["", "short", "x" * 31])
def test_weak_token_rejected(bad):
    with pytest.raises(ValueError):
        check_token_strength(bad)


def test_strong_token_accepted():
    check_token_strength("x" * 32)


# ── run.py wiring ─────────────────────────────────────────────────────────────
def test_run_without_token_returns_app_unchanged(monkeypatch):
    from floormon.server import run
    monkeypatch.delenv("FM_TUNNEL_TOKEN", raising=False)
    app = object()
    assert run._maybe_gate(app) is app


def test_run_with_token_wraps_app(monkeypatch):
    from floormon.server import run
    monkeypatch.setenv("FM_TUNNEL_TOKEN", TOKEN)
    assert isinstance(run._maybe_gate(object()), TunnelGateMiddleware)


def test_run_with_weak_token_refuses_to_start(monkeypatch):
    from floormon.server import run
    monkeypatch.setenv("FM_TUNNEL_TOKEN", "short")
    with pytest.raises(SystemExit):
        run._maybe_gate(object())
