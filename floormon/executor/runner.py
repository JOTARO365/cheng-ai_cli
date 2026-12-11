"""The doer, the control plane's side of the channel, and the named pipe between them.

The doer trusts nothing the control plane says beyond what it can check itself:

  1. the request is signed with the key of this kind of doer, has not expired, and its number has
     not been used before (channel.check, NonceStore);
  2. the approval it names exists, says the same thing (hash, action, arguments), has the risk the
     table gives that action, has enough of the right people (approvals.service.enough), and was
     claimed (used) once by the control plane;
  3. the table of results does not say it is done already, or that it started and never finished (a
     run like that is done again only if the action is the same when done twice).

Then it does the action, writes ``done`` or ``failed`` and answers with a short note that carries no
argument and no credential.

Between the two there is a Windows named pipe on this computer, protected by a second challenge
(a key made from the doer's key).  Nothing listens on the network: there is no TCP socket in this
module.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from datetime import datetime, timedelta
from multiprocessing.connection import AuthenticationError, Client, Listener, answer_challenge, deliver_challenge
from pathlib import Path
from typing import Any, Callable

from floormon.approvals import registry
from floormon.approvals.service import STALE_SEC, ApprovalError, Approvals, enough
from floormon.executor import channel
from floormon.executor.channel import ChannelError, NonceStore
from floormon.hardening import switches

MESSAGE_MAX = 16 * 1024
NOTE_MAX = 200
CALL_SEC = 5.0              # a caller has this long to prove the key and send its request
CALLERS_MAX = 8             # connections being heard at once
PIPE_PREFIX = r"\\.\pipe\vissanic-exec-"


def pipe_address(executor: str) -> str:
    if executor not in registry.EXECUTORS:
        raise ChannelError("unknown_executor")
    return PIPE_PREFIX + executor


def pipe_key(key: bytes) -> bytes:
    """The pipe's own challenge key: not the one that signs requests."""
    return hmac.new(key, b"vissanic pipe", hashlib.sha256).digest()


def _answer(ok: bool, code: str = "", state: str = "", note: str = "", again: bool = False) -> dict:
    return {"ok": ok, "code": code, "state": state, "note": note[:NOTE_MAX], "again": again}


class Executor:
    def __init__(self, executor: str, key: bytes, repo: Any, handlers: dict[str, Callable[[dict], str]], *,
                 clock: Callable[[], datetime], nonces: NonceStore | None = None,
                 audit: Callable[..., None] = lambda event, **fields: None,
                 on: Callable[[], bool] = switches.remediation_on) -> None:
        if executor not in registry.EXECUTORS:
            raise ChannelError("unknown_executor")
        self.kind = executor
        self._key = key
        self._repo = repo                     # reads fm_approval; writes only fm_approval_result
        self._handlers = {name: fn for name, fn in handlers.items()
                          if (registry.lookup(name) is not None and registry.lookup(name).executor == executor)}
        self._now = clock
        self._nonces = nonces or NonceStore()
        self._audit = audit
        self._on = on

    def handle(self, raw: object) -> dict:
        if not self._on():                                    # kill switch FM_REMEDIATION=off
            self._audit("executor_refused", executor=self.kind, why="remediation_off")
            return _answer(False, "remediation_off")
        now = self._now()
        try:
            request = channel.check(raw, self._key, self.kind, now)
        except ChannelError as err:
            self._audit("executor_refused", executor=self.kind, why=err.code)
            return _answer(False, err.code)
        approval_id = request["approval_id"]
        if not self._nonces.use(request["nonce"], datetime.fromisoformat(request["expires"]), now):
            self._audit("executor_refused", executor=self.kind, why="replay", approval=approval_id)
            return _answer(False, "replay")
        refusal = self._approval_problem(request)
        if refusal:
            self._audit("executor_refused", executor=self.kind, why=refusal, approval=approval_id)
            return _answer(False, refusal)
        action = registry.lookup(request["action_type"])
        before = self._repo.results(approval_id)
        started = any(r["note"].startswith("started") for r in before)
        if started:
            last = before[-1]
            if last["state"] == "done":
                return _answer(True, state="done", note="already done", again=True)
            running = last["state"] == "executing" and self._now() - last["ts"] <= timedelta(seconds=STALE_SEC)
            if running:
                return _answer(False, "still_running", "executing")
            if not action.idempotent:                       # it may have happened: a person decides
                if last["state"] != "unknown":
                    self._repo.add_result(approval_id, "unknown", self._now(), "no end was recorded")
                self._audit("executor_refused", executor=self.kind, why="needs_a_person", approval=approval_id)
                return _answer(False, "needs_a_person", "unknown")
        self._repo.add_result(approval_id, "executing", self._now(), "started again" if started else "started")
        handler = self._handlers.get(action.action_type)
        if handler is None:
            self._repo.add_result(approval_id, "failed", self._now(), "no handler")
            return _answer(False, "no_handler", "failed")
        try:
            note = handler(json.loads(request["args_canonical"]))
        except Exception as exc:  # noqa: BLE001 - the answer says what kind of failure, never what it held
            self._repo.add_result(approval_id, "failed", self._now(), type(exc).__name__)
            self._audit("executor_result", executor=self.kind, approval=approval_id, state="failed")
            return _answer(False, "failed", "failed", type(exc).__name__)
        self._repo.add_result(approval_id, "done", self._now(), str(note or "")[:NOTE_MAX])
        self._audit("executor_result", executor=self.kind, approval=approval_id, state="done")
        return _answer(True, state="done", note=str(note or ""))

    def _approval_problem(self, request: dict) -> str:
        """Why the approval behind the request is not good enough, or "" when it is."""
        row = self._repo.get(request["approval_id"])
        if row is None:
            return "no_approval"
        action = registry.lookup(row["action_type"])
        if (action is None or row["action_type"] != request["action_type"] or action.executor != self.kind
                or action.risk != row["risk"]):                                  # the table decides the risk
            return "risk_mismatch"
        if row["args_hash"] != request["args_hash"] or row["args_canonical"] != request["args_canonical"]:
            return "hash_mismatch"
        if row["rejected_ts"] is not None:
            return "rejected"
        if row["used_ts"] is None:
            return "not_claimed"                                                   # nobody used it up first
        good, why = enough(row)
        return "" if good else (why or "not_enough_approvers")


# ── the named pipe ──────────────────────────────────────────────────────────

class _Hurried:
    """A pipe connection that does not wait for ever for the other end."""

    def __init__(self, connection: Any, seconds: float) -> None:
        self._connection = connection
        self._until = time.monotonic() + seconds

    def send_bytes(self, data: bytes) -> None:
        self._connection.send_bytes(data)

    def recv_bytes(self, maxlength: int) -> bytes:
        if not self._connection.poll(max(0.0, self._until - time.monotonic())):
            raise TimeoutError("the caller said nothing")
        return self._connection.recv_bytes(maxlength)


def _hear(executor: Executor, connection: Any, one_at_a_time: threading.Lock) -> None:
    """One caller: the key both ways, one request, one answer.  Whatever it does, only it suffers."""
    key = pipe_key(executor._key)
    with connection:
        caller = _Hurried(connection, CALL_SEC)
        try:
            deliver_challenge(caller, key)
            answer_challenge(caller, key)
        except (AuthenticationError, OSError, EOFError, ValueError):
            return                                                   # a caller without the key
        try:
            message = json.loads(caller.recv_bytes(MESSAGE_MAX))
        except (OSError, ValueError, EOFError):
            reply = _answer(False, "bad_request")
        else:
            with one_at_a_time:                                      # actions never overlap
                reply = executor.handle(message)
        try:
            connection.send_bytes(json.dumps(reply).encode("utf-8"))
        except OSError:
            pass


def serve(executor: Executor, address: str, *, limit: int | None = None,
          ready: threading.Event | None = None) -> None:
    """Answer requests on the pipe.  Each caller is heard on its own thread, so one that stays
    silent or hangs up does not stop the others.  *limit* ends it after that many callers."""
    served, broken = 0, 0
    one_at_a_time, room = threading.Lock(), threading.BoundedSemaphore(CALLERS_MAX)
    heard: list[threading.Thread] = []

    def hear(connection: Any) -> None:
        try:
            _hear(executor, connection, one_at_a_time)
        finally:
            room.release()

    with Listener(address, family="AF_PIPE") as listener:             # the key is asked for in _hear
        if ready is not None:
            ready.set()
        while limit is None or served < limit:
            try:
                connection = listener.accept()
            except OSError:
                broken += 1
                if broken >= 20:                                       # the pipe itself is gone
                    break
                continue
            broken = 0
            served += 1
            if not room.acquire(blocking=False):
                connection.close()
                continue
            heard = [t for t in heard if t.is_alive()]
            heard.append(threading.Thread(target=hear, args=(connection,), daemon=True))
            heard[-1].start()
    for thread in heard:
        thread.join(CALL_SEC * 2)


def send(address: str, key: bytes, request: dict, timeout: float = 10.0) -> dict:
    """The control plane's side: one signed request, one answer.  If the doer cannot be reached
    the caller learns nothing about the outcome, which is why the approval stays "executing"."""
    result: list[dict] = []

    def go() -> None:
        try:
            with Client(address, family="AF_PIPE", authkey=pipe_key(key)) as connection:
                connection.send_bytes(json.dumps(request).encode("utf-8"))
                result.append(json.loads(connection.recv_bytes(MESSAGE_MAX)))
        except (OSError, EOFError, ValueError, AuthenticationError):
            pass

    worker = threading.Thread(target=go, daemon=True)
    worker.start()
    worker.join(timeout)
    if not result:
        raise ChannelError("unreachable")
    return result[0]


class Dispatcher:
    """The control plane: claim the approval (which checks everything again), sign, send."""

    def __init__(self, approvals: Approvals, keys: Path, *, clock: Callable[[], datetime],
                 transport: Callable[[str, bytes, dict], dict] | None = None,
                 on: Callable[[], bool] = switches.remediation_on) -> None:
        self._on = on
        self._approvals = approvals
        self._keys = Path(keys)
        self._now = clock
        self._send = transport or (lambda executor, key, request: send(pipe_address(executor), key, request))

    def run(self, approval_id: str, args: object) -> dict:
        if not self._on():                     # before the approval is claimed: it stays unused
            raise ApprovalError("remediation_off", 503)
        row = self._approvals.consume(approval_id, args)           # raises ApprovalError; burns it only if all is right
        action = registry.lookup(row["action_type"])
        key = channel.read_key(self._keys, action.executor)
        request = channel.sign(channel.make_request(row, self._now()), key)
        return self._send(action.executor, key, request)
