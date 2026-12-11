"""
tests/floormon/test_executor_channel.py
---------------------------------------
The signed channel to the doers (T-63), Windows only for now: a request is signed with the key of
its kind of doer, lives a minute and is used once; the doer checks the approval itself and does
not trust the control plane; a run that died is not repeated unless it is harmless to; the pipe
between them is a named pipe on this computer and no TCP socket is opened.

Not tested here, because it needs separate Windows accounts that only the owner can create: that a
broken-into doer cannot read another doer's key file, and that the AI runner and the doers use
different accounts.  See docs/EXECUTORS.md.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_executor_channel.py -q
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from floormon.approvals import registry
from floormon.approvals.repo import MemoryRepo
from floormon.approvals.service import STALE_SEC, ApprovalError, Approvals
from floormon.executor import channel, runner
from floormon.executor.channel import ChannelError, NonceStore
from floormon.executor.runner import Dispatcher, Executor

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[2]
windows = pytest.mark.skipif(os.name != "nt", reason="Windows only for now")


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


class Site:
    """One approvals store, a control plane and the doers for each kind."""

    def __init__(self, tmp_path, **kwargs):
        self.clock = Clock()
        self.repo = MemoryRepo()
        self.events = []
        audit = lambda event, **f: self.events.append((event, f))                       # noqa: E731
        self.approvals = Approvals(self.repo, clock=self.clock, audit=audit)
        self.keys = tmp_path / "keys"
        for kind in registry.EXECUTORS:
            channel.new_key(self.keys, kind)
        self.calls = []
        self.secret = "CREDENTIAL-CANARY"

        def unlock(args):
            self.calls.append(("unlock", args))
            return "unlocked"

        def create(args):
            self.calls.append(("create", args))
            return "created"

        def reset(args):
            self.calls.append(("reset", args))
            return "reset"

        def boom(args):
            raise RuntimeError(f"the vault said {self.secret}")

        self.handlers = {"accounts.unlock": unlock, "accounts.create": create, "accounts.reset_password": reset,
                         "accounts.suspend": boom, "probe.read_status": lambda a: "up"}
        self.nonces = {kind: NonceStore(tmp_path / f"nonces-{kind}.txt") for kind in registry.EXECUTORS}
        self.doers = {kind: Executor(kind, channel.read_key(self.keys, kind), self.repo, self.handlers,
                                     clock=self.clock, nonces=self.nonces[kind], audit=audit)
                      for kind in registry.EXECUTORS}
        self.sent = []

        def transport(kind, key, request):
            self.sent.append(request)
            return self.doers[kind].handle(request)

        self.dispatcher = Dispatcher(self.approvals, self.keys, clock=self.clock, transport=transport)

    def approved(self, action="accounts.unlock", args=None, by="sam", role="it_admin", risk_people=True):
        args = args if args is not None else {"account": "mint"}
        row = self.approvals.request(requester_sub=by, requester_kind="human", requester_role=role,
                                     action_type=action, args=args)
        if risk_people:
            if row["risk"] == "R3":
                self.approvals.approve(row["approval_id"], approver_sub="boss", approver_role="owner",
                                       seen_hash=row["args_hash"])
            else:
                self.approvals.approve(row["approval_id"], approver_sub="sam", approver_role="it_admin",
                                       seen_hash=row["args_hash"], step_up_at=self.clock.now)
        return row, args

    def signed(self, row, kind=None, now=None):
        kind = kind or registry.lookup(row["action_type"]).executor
        request = channel.make_request(row, now or self.clock.now)
        return channel.sign(request, channel.read_key(self.keys, kind)), request


def code(answer):
    assert answer["ok"] is False, answer
    return answer["code"]


# ── the request itself ──────────────────────────────────────────────────────

def test_a_signed_request_checks_out_and_every_field_is_covered(tmp_path):
    site = Site(tmp_path)
    row, _ = site.approved()
    signed, _ = site.signed(row)
    key = channel.read_key(site.keys, "accounts")
    assert channel.check(signed, key, "accounts", NOW)["approval_id"] == row["approval_id"]
    for name in channel.FIELDS:                                           # change any one: the signature fails
        changed = {**signed, name: signed[name][:-1] + ("0" if signed[name][-1] != "0" else "1")}
        with pytest.raises(ChannelError) as err:
            channel.check(changed, key, "accounts", NOW)
        assert err.value.code in ("bad_mac", "bad_request"), name


def test_each_kind_of_doer_has_its_own_key(tmp_path):
    site = Site(tmp_path)
    keys = {kind: channel.read_key(site.keys, kind) for kind in registry.EXECUTORS}
    assert len(set(keys.values())) == len(registry.EXECUTORS)
    row, _ = site.approved()
    signed, _ = site.signed(row)
    with pytest.raises(ChannelError) as err:
        channel.check(signed, keys["workspace"], "accounts", NOW)            # the wrong key
    assert err.value.code == "bad_mac"
    # A request made for another kind, signed with the right key for *this* doer, is still not its job.
    forged = channel.sign({**channel.make_request(row, NOW), "executor": "workspace"}, keys["workspace"])
    assert site.doers["workspace"].handle(forged)["code"] == "wrong_executor"
    site.approvals.consume(row["approval_id"], {"account": "mint"})
    assert site.doers["accounts"].handle(signed)["ok"] is True


@pytest.mark.parametrize("bad", [None, [], "x", {}, {"mac": "x"}, 5])
def test_malformed_requests_are_refused_without_a_crash(tmp_path, bad):
    site = Site(tmp_path)
    assert code(site.doers["accounts"].handle(bad)) == "bad_request"


def test_a_request_lives_a_minute_and_not_longer_than_that_can_be_made(tmp_path):
    site = Site(tmp_path)
    row, _ = site.approved()
    key = channel.read_key(site.keys, "accounts")
    signed, _ = site.signed(row)
    with pytest.raises(ChannelError) as err:
        channel.check(signed, key, "accounts", NOW + timedelta(seconds=channel.LIFE_SEC + 1))
    assert err.value.code == "expired"
    long_lived = channel.sign({**channel.make_request(row, NOW + timedelta(hours=1))}, key)
    with pytest.raises(ChannelError) as err:
        channel.check(long_lived, key, "accounts", NOW)
    assert err.value.code == "too_long_lived"
    naive = channel.sign({**channel.make_request(row, NOW), "expires": "2026-12-03T09:00:30"}, key)
    with pytest.raises(ChannelError) as err:
        channel.check(naive, key, "accounts", NOW)
    assert err.value.code == "bad_request"


def test_arguments_that_do_not_match_their_hash_are_refused_even_if_signed(tmp_path):
    site = Site(tmp_path)
    row, _ = site.approved()
    key = channel.read_key(site.keys, "accounts")
    request = {**channel.make_request(row, NOW), "args_canonical": '{"account":"boss"}'}
    with pytest.raises(ChannelError) as err:
        channel.check(channel.sign(request, key), key, "accounts", NOW)
    assert err.value.code == "hash_mismatch"


def test_a_number_is_used_once_and_remembered_across_a_restart(tmp_path):
    path = tmp_path / "n.txt"
    store = NonceStore(path)
    soon = NOW + timedelta(seconds=60)
    assert store.use("a" * 32, soon, NOW) is True
    assert store.use("a" * 32, soon, NOW) is False
    assert NonceStore(path).use("a" * 32, soon, NOW) is False               # a new process knows it
    assert NonceStore(path).use("a" * 32, soon, soon + timedelta(seconds=1)) is True     # forgotten once it would be expired anyway


def test_keys_are_made_once_and_never_replaced(tmp_path):
    first = channel.new_key(tmp_path, "probe").read_bytes()
    assert channel.new_key(tmp_path, "probe").read_bytes() == first
    assert len(channel.read_key(tmp_path, "probe")) == 64
    for bad in ("nope", "../x", ""):
        with pytest.raises(ChannelError):
            channel.key_path(tmp_path, bad)
    with pytest.raises(ChannelError) as err:
        channel.read_key(tmp_path, "accounts")
    assert err.value.code == "no_key"
    (tmp_path / "accounts.key").write_bytes(b"short")
    with pytest.raises(ChannelError) as err:
        channel.read_key(tmp_path, "accounts")
    assert err.value.code == "bad_key"


@windows
def test_a_key_file_readable_by_everyone_is_reported(tmp_path):
    path = channel.new_key(tmp_path, "accounts")
    icacls = os.path.expandvars(r"%SystemRoot%\System32\icacls.exe")
    user = os.environ["USERNAME"]
    subprocess.run([icacls, str(path), "/inheritance:r", "/grant:r", f"{user}:(R)"], capture_output=True, check=True)
    assert channel.exposed_to(path) == []
    subprocess.run([icacls, str(path), "/grant", "*S-1-1-0:(R)"], capture_output=True, check=True)       # Everyone
    assert "everyone" in channel.exposed_to(path)
    assert channel.exposed_to(tmp_path / "missing.key") == ["unknown"]


# ── the doer does not trust the control plane ───────────────────────────────

def test_the_whole_path_runs_the_action_once_and_writes_the_result(tmp_path):
    site = Site(tmp_path)
    row, args = site.approved()
    answer = site.dispatcher.run(row["approval_id"], args)
    assert answer == {"ok": True, "code": "", "state": "done", "note": "unlocked", "again": False}
    assert site.calls == [("unlock", {"account": "mint"})]
    assert [(r["state"], r["note"]) for r in site.repo.results(row["approval_id"])] == [
        ("executing", ""), ("executing", "started"), ("done", "unlocked")]
    assert site.approvals.state(row["approval_id"]) == "done"
    with pytest.raises(ApprovalError) as err:                              # the control plane cannot use it twice
        site.dispatcher.run(row["approval_id"], args)
    assert err.value.code == "already_used" and len(site.calls) == 1


def test_a_request_for_an_approval_nobody_claimed_is_refused(tmp_path):
    site = Site(tmp_path)
    row, _ = site.approved()
    signed, _ = site.signed(row)                                          # signed, but never consumed
    assert code(site.doers["accounts"].handle(signed)) == "not_claimed"
    assert site.calls == []


def test_a_signed_request_for_an_approval_that_does_not_exist_is_refused(tmp_path):
    site = Site(tmp_path)
    row, _ = site.approved()
    ghost = {**row, "approval_id": "0" * 32}
    signed, _ = site.signed(ghost)
    assert code(site.doers["accounts"].handle(signed)) == "no_approval"


def test_the_arguments_must_be_the_ones_that_were_approved(tmp_path):
    site = Site(tmp_path)
    row, args = site.approved()
    site.approvals.consume(row["approval_id"], args)
    other = site.approved(args={"account": "nok"})[0]
    key = channel.read_key(site.keys, "accounts")
    swapped = channel.sign({**channel.make_request(row, NOW), "args_canonical": other["args_canonical"],
                            "args_hash": other["args_hash"]}, key)
    assert code(site.doers["accounts"].handle(swapped)) == "hash_mismatch"
    assert site.calls == []


def test_the_doer_takes_the_risk_from_the_table_not_from_the_row(tmp_path):
    site = Site(tmp_path)
    row, args = site.approved("accounts.create", {"account": "x.y", "role": "dept_member", "dept": "sales"}, by="ann", role="it_staff")
    site.approvals.consume(row["approval_id"], {"account": "x.y", "role": "dept_member", "dept": "sales"})
    site.repo._rows[row["approval_id"]]["risk"] = "R1"                         # a control plane that lowered it
    signed, _ = site.signed(site.repo.get(row["approval_id"]))
    assert code(site.doers["accounts"].handle(signed)) == "risk_mismatch"


def test_too_few_people_on_an_approval_stop_the_doer_even_if_it_was_claimed(tmp_path):
    site = Site(tmp_path)
    row, args = site.approved("accounts.create", {"account": "x.y", "role": "dept_member", "dept": "sales"},
                              by="ann", role="it_staff", risk_people=False)
    site.repo.claim(row["approval_id"], NOW)                                 # forced by something that skipped the rules
    signed, _ = site.signed(site.repo.get(row["approval_id"]))
    assert code(site.doers["accounts"].handle(signed)) == "needs_second_person"
    assert site.calls == []


def test_a_rejected_approval_is_never_done(tmp_path):
    site = Site(tmp_path)
    row, args = site.approved()
    site.approvals.consume(row["approval_id"], args)
    site.repo._rows[row["approval_id"]]["rejected_ts"] = NOW
    signed, _ = site.signed(site.repo.get(row["approval_id"]))
    assert code(site.doers["accounts"].handle(signed)) == "rejected"


def test_the_same_signed_request_cannot_be_sent_again(tmp_path):
    site = Site(tmp_path)
    row, args = site.approved()
    site.dispatcher.run(row["approval_id"], args)
    assert code(site.doers["accounts"].handle(site.sent[0])) == "replay"
    assert len(site.calls) == 1


def test_a_fresh_request_for_something_already_done_is_answered_not_done_again(tmp_path):
    site = Site(tmp_path)
    row, args = site.approved()
    site.dispatcher.run(row["approval_id"], args)
    again, _ = site.signed(site.repo.get(row["approval_id"]))                 # new number, correct signature
    answer = site.doers["accounts"].handle(again)
    assert answer["ok"] is True and answer["again"] is True and answer["state"] == "done"
    assert len(site.calls) == 1


# ── a run that died ─────────────────────────────────────────────────────────

def test_a_run_that_died_is_repeated_only_if_it_is_harmless_to(tmp_path):
    site = Site(tmp_path)
    harmless, args = site.approved("accounts.unlock", {"account": "mint"})
    site.approvals.consume(harmless["approval_id"], args)
    site.repo.add_result(harmless["approval_id"], "executing", NOW, "started")              # the doer died after this
    site.clock.now = NOW + timedelta(seconds=STALE_SEC + 1)
    signed, _ = site.signed(site.repo.get(harmless["approval_id"]), now=site.clock.now)
    assert site.doers["accounts"].handle(signed)["ok"] is True and site.calls == [("unlock", {"account": "mint"})]

    risky, rargs = site.approved("accounts.reset_password", {"account": "mint"})
    site.approvals.consume(risky["approval_id"], rargs)
    site.repo.add_result(risky["approval_id"], "executing", site.clock.now, "started")
    site.clock.now += timedelta(seconds=STALE_SEC + 1)
    signed, _ = site.signed(site.repo.get(risky["approval_id"]), now=site.clock.now)
    answer = site.doers["accounts"].handle(signed)
    assert code(answer) == "needs_a_person" and answer["state"] == "unknown"
    assert ("reset", {"account": "mint"}) not in site.calls                       # it was not done again by itself
    assert site.approvals.state(risky["approval_id"]) == "unknown"


def test_a_run_that_is_still_going_is_not_started_a_second_time(tmp_path):
    site = Site(tmp_path)
    row, args = site.approved()
    site.approvals.consume(row["approval_id"], args)
    site.repo.add_result(row["approval_id"], "executing", NOW, "started")
    signed, _ = site.signed(site.repo.get(row["approval_id"]))
    assert code(site.doers["accounts"].handle(signed)) == "still_running"
    assert site.calls == []


# ── what the doer says and keeps ────────────────────────────────────────────

def test_a_failure_is_recorded_without_what_the_action_held(tmp_path):
    site = Site(tmp_path)
    row, args = site.approved("accounts.suspend", {"account": "mint"}, by="ann", role="it_staff")
    answer = site.dispatcher.run(row["approval_id"], args)
    assert answer["ok"] is False and answer["state"] == "failed" and answer["note"] == "RuntimeError"
    everything = repr(answer) + repr(site.repo.results(row["approval_id"])) + repr(site.events)
    assert site.secret not in everything
    assert site.approvals.state(row["approval_id"]) == "failed"


def test_the_arguments_are_not_in_the_audit_record(tmp_path):
    site = Site(tmp_path)
    row, args = site.approved("accounts.unlock", {"account": "SECRET-ACCOUNT-CANARY"})
    site.dispatcher.run(row["approval_id"], args)
    assert "SECRET-ACCOUNT-CANARY" not in repr(site.events) and any(e == "executor_result" for e, _ in site.events)


def test_an_action_with_no_handler_fails_cleanly(tmp_path):
    site = Site(tmp_path)
    row, args = site.approved("workspace.restart_service", {"service": "files", "host": "srv1"})
    answer = site.dispatcher.run(row["approval_id"], args)
    assert answer["code"] == "no_handler" and site.approvals.state(row["approval_id"]) == "failed"


def test_a_doer_only_carries_actions_of_its_own_kind(tmp_path):
    site = Site(tmp_path)
    own = site.doers["probe"]._handlers
    assert set(own) == {"probe.read_status"}
    assert set(site.doers["accounts"]._handlers) == {"accounts.unlock", "accounts.create",
                                                     "accounts.reset_password", "accounts.suspend"}
    assert site.doers["notify"]._handlers == {}


def test_every_action_belongs_to_a_known_kind_of_doer():
    assert {a.executor for a in registry.ACTIONS.values()} <= set(registry.EXECUTORS)
    assert registry.ACTIONS["probe.read_status"].executor == "probe"
    assert all(a.risk == "R1" for a in registry.ACTIONS.values() if a.executor == "probe")      # the reader only reads


# ── the pipe ────────────────────────────────────────────────────────────────

def _serve(site, kind, limit):
    address = runner.pipe_address(kind) + f"-test-{os.getpid()}-{threading.get_ident()}"
    ready = threading.Event()
    thread = threading.Thread(target=runner.serve, args=(site.doers[kind], address), kwargs={"limit": limit, "ready": ready},
                              daemon=True)
    thread.start()
    assert ready.wait(5)
    return address, thread


@windows
def test_a_request_goes_through_a_real_named_pipe(tmp_path):
    site = Site(tmp_path)
    row, args = site.approved()
    address, thread = _serve(site, "accounts", 2)
    site.dispatcher._send = lambda kind, key, request: runner.send(address, key, request)
    answer = site.dispatcher.run(row["approval_id"], args)
    assert answer["ok"] is True and answer["note"] == "unlocked" and len(site.calls) == 1
    # A caller that does not hold the key is turned away at the door, before any message is read.
    with pytest.raises(ChannelError) as err:
        runner.send(address, b"x" * 64, {"anything": 1}, timeout=3)
    assert err.value.code == "unreachable"
    thread.join(5)


@windows
def test_junk_on_the_pipe_is_refused_and_the_doer_goes_on(tmp_path):
    site = Site(tmp_path)
    key = channel.read_key(site.keys, "probe")
    address, thread = _serve(site, "probe", 2)
    assert runner.send(address, key, {"not": "a request"})["code"] == "bad_request"
    row, args = site.approved("probe.read_status", {"device": "sw-core"})
    site.approvals.consume(row["approval_id"], args)
    signed, _ = site.signed(site.repo.get(row["approval_id"]))
    assert runner.send(address, key, signed)["ok"] is True
    thread.join(5)


@windows
def test_callers_that_stay_silent_or_hang_up_do_not_stop_the_doer(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "CALL_SEC", 1.0)
    site = Site(tmp_path)
    address, thread = _serve(site, "probe", 3)
    silent = open(address, "r+b", buffering=0)                  # connects and says nothing
    open(address, "rb", buffering=0).close()                    # connects and hangs up at once
    key = channel.read_key(site.keys, "probe")
    assert runner.send(address, key, {"not": "a request"}, timeout=5)["code"] == "bad_request"
    thread.join(10)
    assert not thread.is_alive()
    silent.close()


@windows
def test_nobody_is_home_means_unreachable_and_the_approval_stays_executing(tmp_path):
    site = Site(tmp_path)
    row, args = site.approved()
    site.dispatcher._send = lambda kind, key, request: runner.send(runner.pipe_address(kind) + "-nobody", key, request, timeout=2)
    with pytest.raises(ChannelError) as err:
        site.dispatcher.run(row["approval_id"], args)
    assert err.value.code == "unreachable"
    assert [r["state"] for r in site.repo.results(row["approval_id"])] == ["executing"]
    site.clock.now = NOW + timedelta(seconds=STALE_SEC + 1)
    assert site.approvals.state(row["approval_id"]) == "unknown"             # nobody knows: a person looks


def test_no_network_socket_is_ever_opened_by_the_channel():
    for name in ("channel.py", "runner.py", "__init__.py"):
        source = (ROOT / "floormon" / "executor" / name).read_text(encoding="utf-8")
        body = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith(("#", '"""')))
        for banned in ("AF_INET", "socket.socket(", "bind((", "asyncio.start_server", "http.server", "uvicorn"):
            assert banned not in body, (name, banned)
    assert 'family="AF_PIPE"' in (ROOT / "floormon" / "executor" / "runner.py").read_text(encoding="utf-8")
    assert runner.pipe_address("accounts").startswith("\\\\.\\pipe\\")


def test_the_pipe_key_is_not_the_signing_key(tmp_path):
    key = b"a" * 64
    assert runner.pipe_key(key) != key and len(runner.pipe_key(key)) == 32
    assert json.dumps({"ok": True}) and runner.pipe_address("probe") != runner.pipe_address("accounts")
    with pytest.raises(ChannelError):
        runner.pipe_address("everything")
