"""FX-95: the locality layer is tried against every route the real app has.

test_locality_middleware.py uses a two-route stand-in; a route added to create_app()
that somehow escaped the layer would not be caught there.  This walks app.routes.
"""
from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from floormon.accounts.repo import MemoryRepo
from floormon.accounts.service import AccountService
from floormon.server.app import create_app
from floormon.server.run import _LabStore, _wrap_asgi

BASE = "http://127.0.0.1:8765"


def _app():
    app = create_app(store=_LabStore(), floor_data={"rooms": [], "devices": [], "links": []},
                     accounts=AccountService(MemoryRepo()), monitoring=True,
                     public_base_url=BASE, allowed_origins=frozenset({BASE}))
    return app


def _walk(routes, prefix=""):
    """Yield (kind, path template).  Includes routers added with include_router, which
    this FastAPI version keeps as wrapper objects holding the original router."""
    for route in routes:
        name = type(route).__name__
        if hasattr(route, "original_router"):
            yield from _walk(route.original_router.routes, prefix + (route.include_context.prefix or ""))
        elif "WebSocket" in name:
            yield "ws", prefix + route.path
        elif name == "Mount":
            yield "mount", prefix + route.path
        elif hasattr(route, "path"):
            yield "http", prefix + route.path


def _paths(app):
    """(kind, concrete path) for every route; path parameters filled with a dummy."""
    found = []
    for kind, template in _walk(app.routes):
        concrete = re.sub(r"\{[^}]*\}", "x", template)
        found.append(("http", concrete.rstrip("/") + "/x") if kind == "mount" else (kind, concrete))
    return found


def _client():
    app = _app()
    return app, TestClient(_wrap_asgi(app), client=("127.0.0.1", 50000), base_url=BASE,
                           follow_redirects=False)


def test_the_app_has_routes_worth_walking():
    app, _ = _client()
    kinds = [k for k, _ in _paths(app)]
    assert kinds.count("http") >= 20 and "ws" in kinds


@pytest.mark.parametrize("via", [
    {"cf-connecting-ip": "203.0.113.9"}, {"x-forwarded-for": "203.0.113.9"},
    {"forwarded": "for=203.0.113.9"}, {"x-real-ip": "203.0.113.9"},
    {"cf-ray": "abc"}, {"x-cheng-proxy": "1"}, {"cf-connecting-ip": ""}])
def test_no_route_answers_a_request_that_came_through_a_proxy(via):
    app, client = _client()
    answered = []
    for kind, path in _paths(app):
        if kind == "ws":
            try:
                with client.websocket_connect(path, headers=via) as sock:
                    sock.receive_text()
                answered.append(("ws", path))
            except WebSocketDisconnect:
                pass
            continue
        for method in ("GET", "POST"):
            r = client.request(method, path, headers=via)
            if r.status_code != 403 or r.json().get("error", {}).get("code") != "local_only":
                answered.append((method, path, r.status_code))
    assert answered == []


def test_a_public_host_name_is_refused_on_every_route():
    app, _ = _client()
    outside = TestClient(_wrap_asgi(app), client=("127.0.0.1", 50000),
                         base_url="https://abc.trycloudflare.com", follow_redirects=False)
    answered = [(path, outside.get(path).status_code) for kind, path in _paths(app)
                if kind == "http" and outside.get(path).status_code != 403]
    assert answered == []
