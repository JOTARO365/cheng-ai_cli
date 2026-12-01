"""The three calls an agent on a staff computer makes to the staff door.

    POST /agent/enroll {code, hostname}                   -> {token, computer}
    POST /agent/next   {}          Bearer token            -> {job: {id, runbook, sha256} | null}
    POST /agent/result {job_id, exit_code, output, refused}  Bearer token

A job names a runbook the computer already has; no command is ever sent.  The
registration code works once; the key it buys is only this computer's.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from floormon.work import notices
from floormon.work.rules import WorkError

log = logging.getLogger(__name__)


def add_routes(app: FastAPI, *, remote: Any, read: Callable, ok: Callable, error: Callable,
               record: Callable, state: Any) -> None:
    async def do(work: Callable, *args: Any) -> tuple[Any, JSONResponse | None]:
        try:
            return await asyncio.to_thread(work, *args), None
        except WorkError as exc:
            return None, error(exc.code, exc.code, exc.status)
        except Exception as exc:  # noqa: BLE001 - e.g. the database is unreachable
            log.warning("agent: store failed: %s", type(exc).__name__)
            return None, error("store_error", "store_error", 500)

    async def computer(request: Request) -> tuple[dict | None, JSONResponse | None]:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        return await do(remote.agent, token.strip() if scheme.lower() == "bearer" else "")

    @app.post("/agent/enroll")
    async def enroll(request: Request) -> JSONResponse:
        body = await read(request)
        done, bad = await do(remote.enroll, body.get("code"), body.get("hostname"))
        if bad is not None:
            return bad
        token, found = done
        await record("agent:" + found["name"], "computer_enroll", found["name"],
                     hostname=found["hostname"])
        return ok({"token": token, "computer": found["name"]}, status=201)

    @app.post("/agent/next")
    async def next_job(request: Request) -> JSONResponse:
        found, bad = await computer(request)
        if bad is not None:
            return bad
        job, bad = await do(remote.next_job, found)
        if bad is not None:
            return bad
        if job:
            await record("agent:" + found["name"], "job_taken", str(job["id"]), step=job["runbook"])
        return ok({"job": job})

    @app.post("/agent/result")
    async def result(request: Request) -> JSONResponse:
        found, bad = await computer(request)
        if bad is not None:
            return bad
        body = await read(request)
        job, bad = await do(remote.report, found, body.get("job_id"), body.get("exit_code"),
                            body.get("output"), body.get("refused"))
        if bad is not None:
            return bad
        await record("agent:" + found["name"], "job_result", str(job["job_id"]),
                     decision=job["status"], exit_code=job["exit_code"], step=job["runbook"])
        if state is not None and job["status"] == "failed":
            notices.send(state, "job_failed", {
                "ticket": job["ticket_id"], "computer": found["name"], "runbook": job["runbook"]})
        return ok({"status": job["status"]})
