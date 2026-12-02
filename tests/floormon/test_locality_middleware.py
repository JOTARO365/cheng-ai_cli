"""FX-92: every request that arrives through a tunnel/proxy is refused app-wide unless the
tunnel gate approved it — not just the routes that remembered to call a guard.

A tunnel (cloudflared) connects from 127.0.0.1, so the peer alone proves nothing; it
adds forwarding headers and keeps its public Host name.
"""
import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from floormon.server.locality import LocalityMiddleware
from floormon.server.tunnel_gate import TunnelGateMiddleware, COOKIE_NAME

TOKEN = "k" * 40
LOCAL = {"client": ("127.0.0.1", 50000), "base_url": "http://127.0.0.1:8765"}


def _app() -> FastAPI:
    app = FastAPI()

    @app.get("/api/v1/status")          # no session needed — the leak FX-92 is about
    def status():
        return {"ok": True}

    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        await sock.accept()
        await sock.send_text("snap")
        await sock.close()

    return app


def _client(gated: bool = False, **kw) -> TestClient:
    asgi = LocalityMiddleware(_app())
    if gated:
        asgi = TunnelGateMiddleware(asgi, token=TOKEN)
    opts = dict(LOCAL); opts.update(kw)
    return TestClient(asgi, follow_redirects=False, **opts)


def test_direct_local_passes():
    assert _client().get("/api/v1/status").status_code == 200


@pytest.mark.parametrize("hdr", ["cf-connecting-ip", "x-forwarded-for", "forwarded", "x-real-ip", "cf-ray", "x-cheng-proxy"])
def test_forwarded_request_refused(hdr):
    r = _client().get("/api/v1/status", headers={hdr: "203.0.113.9"})
    assert r.status_code == 403


@pytest.mark.parametrize("hdr", ["cf-connecting-ip", "x-forwarded-for", "forwarded", "x-real-ip", "cf-ray", "x-cheng-proxy"])
def test_forwarding_header_with_no_value_still_refused(hdr):
    """FX-95: present-but-empty is not absent."""
    assert _client().get("/api/v1/status", headers={hdr: ""}).status_code == 403


def test_public_host_refused():
    r = _client(base_url="https://abc.trycloudflare.com").get("/api/v1/status")
    assert r.status_code == 403


def test_remote_peer_refused():
    assert _client(client=("203.0.113.9", 1)).get("/api/v1/status").status_code == 403


def test_forwarded_websocket_refused():
    with pytest.raises(WebSocketDisconnect):
        with _client().websocket_connect("/ws", headers={"cf-connecting-ip": "203.0.113.9"}) as s:
            s.receive_text()


def test_gate_approved_tunnel_request_passes():
    c = _client(gated=True, base_url="https://abc.trycloudflare.com")
    r = c.get("/api/v1/status", headers={"cf-connecting-ip": "203.0.113.9", "cookie": f"{COOKIE_NAME}={TOKEN}"})
    assert r.status_code == 200


def test_gate_approved_websocket_passes():
    c = _client(gated=True, base_url="https://abc.trycloudflare.com")
    with c.websocket_connect("/ws", headers={"cf-connecting-ip": "203.0.113.9", "cookie": f"{COOKIE_NAME}={TOKEN}"}) as s:
        assert s.receive_text() == "snap"


def test_trusted_proxy_opt_out(monkeypatch):
    monkeypatch.setenv("FM_ALLOW_FORWARDED", "1")
    r = _client().get("/api/v1/status", headers={"x-forwarded-for": "10.0.0.5"})
    assert r.status_code == 200


def test_run_wraps_app_with_locality(monkeypatch):
    from floormon.server import run
    monkeypatch.delenv("FM_TUNNEL_TOKEN", raising=False)
    assert isinstance(run._wrap_asgi(object()), LocalityMiddleware)


def test_run_puts_gate_outside_locality(monkeypatch):
    from floormon.server import run
    monkeypatch.setenv("FM_TUNNEL_TOKEN", TOKEN)
    outer = run._wrap_asgi(object())
    assert isinstance(outer, TunnelGateMiddleware) and isinstance(outer.app, LocalityMiddleware)
