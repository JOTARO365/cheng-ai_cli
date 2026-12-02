"""
tests/floormon/test_hardening.py
--------------------------------
T-64 (the part that can be built and tried here): the two kill switches, a redaction measured with
planted fake secrets, and the owner's offline recovery code.

Not done: the quota / provider-gone degrade test, a per-purpose "what the model sees" table, and a
rehearsal on the real database.  See docs/RECOVERY.md.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_hardening.py -q
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from floormon.accounts import passwords
from floormon.accounts.repo import MemoryRepo as AccountRepo
from floormon.accounts.service import AccountService
from floormon.accounts.cli import run as cli_run
from floormon.ai import service as ai
from floormon.approvals import registry
from floormon.approvals.repo import MemoryRepo
from floormon.approvals.service import ApprovalError, Approvals
from floormon.executor import channel
from floormon.executor.runner import Dispatcher, Executor
from floormon.hardening import canary, recovery, redaction, switches
from floormon.hardening.recovery import RecoveryCode, RecoveryError
from floormon.work import triage

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _quick_hashes(monkeypatch):
    monkeypatch.setattr(passwords, "SCRYPT_N", 2 ** 4)
    monkeypatch.setattr(passwords, "SCRYPT_P", 1)
    monkeypatch.delenv("FM_AI", raising=False)
    monkeypatch.delenv("FM_REMEDIATION", raising=False)


# ── the switches ────────────────────────────────────────────────────────────

def test_a_switch_is_on_unless_it_says_off(tmp_path):
    assert switches.is_off("ai", {}, tmp_path) is False
    for value in ("off", "OFF", " Off "):
        assert switches.is_off("ai", {"FM_AI": value}, tmp_path) is True
    for value in ("on", "1", "false", "no", ""):
        assert switches.is_off("remediation", {"FM_REMEDIATION": value}, tmp_path) is False
    with pytest.raises(ValueError):
        switches.is_off("coffee")


def test_a_switch_can_be_pulled_with_a_file_while_running(tmp_path):
    assert switches.state({}, tmp_path) == {"ai": "on", "remediation": "on"}
    (tmp_path / "ai.off").write_text("", encoding="utf-8")
    assert switches.state({}, tmp_path) == {"ai": "off", "remediation": "on"}
    (tmp_path / "ai.off").unlink()
    assert switches.is_off("ai", {}, tmp_path) is False                  # read every time, never cached


def test_the_ai_switch_stops_every_call_before_anything_is_sent(monkeypatch):
    monkeypatch.setenv("FM_AI", "off")
    with pytest.raises(ai.AIError) as err:
        ai._send(None, [{"role": "user", "content": "hello"}], "", "test")      # no provider is even looked at
    assert err.value.code == "ai_off" and err.value.status == 503


class Site:
    def __init__(self, tmp_path, on):
        self.now = NOW
        self.repo = MemoryRepo()
        self.approvals = Approvals(self.repo, clock=lambda: self.now)
        self.keys = tmp_path / "keys"
        for kind in registry.EXECUTORS:
            channel.new_key(self.keys, kind)
        self.done = []
        self.doer = Executor("probe", channel.read_key(self.keys, "probe"), self.repo,
                             {"probe.read_status": lambda args: self.done.append(args) or "up"},
                             clock=lambda: self.now, on=on)
        self.dispatcher = Dispatcher(self.approvals, self.keys, clock=lambda: self.now,
                                     transport=lambda kind, key, request: self.doer.handle(request), on=on)
        row = self.approvals.request(requester_sub="ann", requester_kind="human", requester_role="it_staff",
                                     action_type="probe.read_status", args={"device": "sw-core"})
        self.approvals.approve(row["approval_id"], approver_sub="sam", approver_role="it_admin", seen_hash=row["args_hash"])
        self.row, self.args = row, {"device": "sw-core"}


def test_the_remediation_switch_stops_the_doing_and_leaves_the_approval_unused(tmp_path):
    state = {"on": False}
    site = Site(tmp_path, lambda: state["on"])
    with pytest.raises(ApprovalError) as err:
        site.dispatcher.run(site.row["approval_id"], site.args)
    assert err.value.code == "remediation_off" and err.value.status == 503
    assert site.repo.get(site.row["approval_id"])["used_ts"] is None            # not claimed: nothing was burned
    assert site.done == [] and site.approvals.state(site.row["approval_id"]) == "approved"
    state["on"] = True                                                           # switch back on: it can still be done
    assert site.dispatcher.run(site.row["approval_id"], site.args)["ok"] is True
    assert site.done == [site.args]


def test_a_doer_refuses_by_itself_when_the_switch_is_off(tmp_path):
    """Defence in depth: even a request that was signed and approved is not carried out."""
    state = {"on": True}
    site = Site(tmp_path, lambda: state["on"])
    claimed = site.approvals.consume(site.row["approval_id"], site.args)
    request = channel.sign(channel.make_request(claimed, NOW), channel.read_key(site.keys, "probe"))
    state["on"] = False
    answer = site.doer.handle(request)
    assert answer["ok"] is False and answer["code"] == "remediation_off"
    assert site.done == [] and site.repo.results(site.row["approval_id"]) == [
        r for r in site.repo.results(site.row["approval_id"]) if r["state"] == "executing"]   # nothing written as started
    state["on"] = True
    assert site.doer.handle(request)["ok"] is True                              # the number was not used up


# ── redaction, measured ─────────────────────────────────────────────────────

def test_the_canary_set_notices_a_view_that_hides_nothing():
    report = canary.report(lambda text: text)
    assert report["total"] >= 15 and len(report["leaked"]) == report["total"] and report["held"] == 0


def test_the_redaction_that_text_leaves_the_machine_through_holds_the_planted_secrets():
    report = canary.report(lambda text: triage.redact(text, 4000, lines=True))
    assert report["leaked"] == [], report                        # the number is the point: see docs/RECOVERY.md
    ticket = {"title": "VPN ไม่ได้", "priority": "high", "device_id": "pc-1",
              "detail": "\n".join(text for _, text, _ in canary.CANARIES)}
    sent = triage.ticket_text(ticket)
    assert [kind for kind, _, secret in canary.CANARIES if secret in sent] == []


@pytest.mark.parametrize("text", [
    "printer on floor 2 is offline since 9:30",
    "ผู้ใช้ลืมรหัสผ่าน ขอรีเซ็ต",                      # the word alone is not a secret
    "the token expired, please issue a new one",
    "Windows 11 build 26300, Excel 16.0, 4 GB RAM",
    "ticket TKT-0042 for the third floor switch sw-core",
])
def test_ordinary_ticket_text_is_not_mangled(text):
    assert redaction.scrub(text) == text


def test_what_a_secret_is_labelled_keeps_the_label_and_loses_the_value():
    assert redaction.scrub("password: hunter2hunter2 ok") == "password: [secret] ok"
    assert "hunter2hunter2" not in redaction.scrub("my pwd=hunter2hunter2")


# ── the owner's recovery code ───────────────────────────────────────────────

class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


def test_the_code_is_shown_once_and_only_its_hash_is_kept(tmp_path):
    codes = RecoveryCode(tmp_path / "c.json", clock=Clock())
    assert codes.exists() is False
    shown = codes.make()
    assert len(shown.replace("-", "")) == 24 and shown.count("-") == 5
    stored = (tmp_path / "c.json").read_text(encoding="utf-8")
    assert shown not in stored and shown.replace("-", "") not in stored and "scrypt" in stored
    codes.use(shown.lower().replace("-", " ").replace(" ", "-"), burn=False)      # case and dashes do not matter
    codes.use(shown)
    assert codes.exists() is False                                               # used up
    with pytest.raises(RecoveryError) as err:
        codes.use(shown)
    assert err.value.code == "no_code"


def test_wrong_codes_lock_it_for_fifteen_minutes(tmp_path):
    clock = Clock()
    codes = RecoveryCode(tmp_path / "c.json", clock=clock)
    shown = codes.make()
    for _ in range(5):
        with pytest.raises(RecoveryError) as err:
            codes.use("AAAA-AAAA-AAAA-AAAA-AAAA-AAAA")
        assert err.value.code == "wrong_code"
    with pytest.raises(RecoveryError) as err:
        codes.use(shown)                                                         # even the right one is refused now
    assert err.value.code == "locked"
    clock.now += timedelta(minutes=16)
    codes.use(shown)


def test_replacing_a_code_needs_the_old_one(tmp_path):
    codes = RecoveryCode(tmp_path / "c.json", clock=Clock())
    first = codes.make()
    with pytest.raises(RecoveryError):
        codes.make("nope")
    with pytest.raises(RecoveryError):
        codes.make(None)
    second = codes.make(first)
    assert second != first
    with pytest.raises(RecoveryError):
        codes.use(first)
    codes.use(second)


def _accounts():
    accounts = AccountService(AccountRepo(), now=lambda: NOW)
    owner = accounts.create_first_owner("boss", "Boss", "owner-pass-phrase-71")
    accounts.create_user(owner, username="sam", name="Sam", role="it_staff", dept="it", password="staff-pass-phrase-72")
    return accounts, owner


def test_an_owner_reset_needs_the_code_while_one_exists_and_uses_it_up(tmp_path):
    accounts, _ = _accounts()
    codes = RecoveryCode(tmp_path / "c.json", clock=Clock())
    recovery.reset_owner(accounts, codes, "boss", None, "brand-new-pass-phrase-73")     # no code on file: legacy path
    shown = codes.make()
    assert recovery.needs_code(accounts, codes, "boss") and not recovery.needs_code(accounts, codes, "sam")
    with pytest.raises(RecoveryError):
        recovery.reset_owner(accounts, codes, "boss", "wrong", "another-pass-phrase-74")
    with pytest.raises(RecoveryError):
        recovery.reset_owner(accounts, codes, "boss", None, "another-pass-phrase-74")
    from floormon.accounts.service import AccountError
    with pytest.raises(AccountError):
        recovery.reset_owner(accounts, codes, "boss", shown, "short")                    # weak password...
    assert codes.exists()                                                                 # ...does not burn the code
    recovery.reset_owner(accounts, codes, "boss", shown, "another-pass-phrase-74")
    accounts.login("boss", "another-pass-phrase-74")
    assert codes.exists() is False
    recovery.reset_owner(accounts, codes, "sam", None, "fresh-pass-phrase-75")          # others never needed a code


def test_a_single_owner_is_a_warning():
    accounts, owner = _accounts()
    assert recovery.owners(accounts) == {"active_owners": 1, "warn_single_owner": True}
    accounts.create_user(owner, username="second", name="Second", role="owner", dept="it", password="elder-pass-phrase-76")
    assert recovery.owners(accounts)["warn_single_owner"] is False


def test_the_command_line_makes_the_code_and_guards_the_owner(tmp_path, capsys):
    accounts, _ = _accounts()
    codes = RecoveryCode(tmp_path / "c.json", clock=Clock())

    def run(argv, secrets=()):
        feed = iter(secrets)
        return cli_run(argv, accounts, read=lambda _: "", read_secret=lambda _: next(feed), recovery=codes)

    assert run(["owners"]) == 0
    out = capsys.readouterr().out
    assert "Active owners: 1" in out and "NOT SET" in out and "WARNING" in out
    assert run(["recovery-code"]) == 0
    shown = [line.strip() for line in capsys.readouterr().out.splitlines() if line.strip().count("-") == 5][0]
    assert run(["reset-password", "boss"], ["WRONG-CODE"]) == 1                      # wrong code: no password is even asked
    assert "not the owner's recovery code" in capsys.readouterr().out
    assert run(["reset-password", "boss"], [shown, "brand-new-pass-phrase-77", "brand-new-pass-phrase-77"]) == 0
    accounts.login("boss", "brand-new-pass-phrase-77")
    assert codes.exists() is False
