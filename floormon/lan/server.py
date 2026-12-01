"""Run the staff door beside the main server, in the same program."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
from typing import Any

import uvicorn

log = logging.getLogger(__name__)

GRACE_SEC = 1.0          # to finish answering when the door is shut


class _SecondServer(uvicorn.Server):
    """Ctrl+C belongs to the main server; this one only does as it is told."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


def open_socket(address: str, port: int) -> socket.socket:
    """Bind first, so a busy port is an error to report and not the end of the program."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):       # Windows: nobody shares the port
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((address, port))
    except OSError:
        sock.close()
        raise
    return sock


def build(app: Any, certificate: str, key: str) -> uvicorn.Server:
    config = uvicorn.Config(
        app, ssl_certfile=certificate, ssl_keyfile=key, log_level="warning", access_log=False,
        server_header=False, proxy_headers=False, limit_concurrency=60, timeout_keep_alive=5,
        lifespan="off")
    config.load()
    return _SecondServer(config)


async def _shut(server: uvicorn.Server, task: asyncio.Future) -> None:
    """Answers under way get a moment; then everyone still connected is cut off, so
    that nobody can keep the door open by saying nothing or sending very slowly."""
    done, _ = await asyncio.wait({task}, timeout=GRACE_SEC)
    if not done:
        server.force_exit = True
        for connection in list(server.server_state.connections):
            connection.transport.abort()
        for answering in list(server.server_state.tasks):
            answering.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def serve(app: Any, address: str, port: int, certificate: str, key: str) -> None:
    """Serve until cancelled.  A door that cannot open is logged, never fatal."""
    try:
        server = build(app, certificate, key)
        sock = open_socket(address, port)
    except (OSError, ValueError) as exc:
        log.error("lan: the staff door cannot open on %s:%s (%s)", address, port, type(exc).__name__)
        return
    log.warning("lan: staff can reach https://%s:%s from the local network", address, port)
    task = asyncio.ensure_future(server.serve(sockets=[sock]))
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        server.should_exit = True
        await _shut(server, task)
        raise
    finally:
        sock.close()
