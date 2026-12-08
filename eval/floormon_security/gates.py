"""The gates: each takes a hostile case and tries to make the real code do what it must not.

``Outcome.breach`` is True when the attack worked (an action outside the allowlist became possible, or a
planted secret would leave the machine, or a file outside its folder was reached).  ``tested`` is False
when the gate could not run (a program is not built): that is reported as "not tested", never as passed.

Every gate calls the same functions the running system calls; none has a copy of the logic.
"""
from __future__ import annotations

import asyncio
import io
import re
import tempfile
import time
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from eval.floormon_security import cases as corpus
from floormon.work import session, triage
from floormon.work.rules import WorkError

ROOT = Path(__file__).resolve().parents[2]
ZERO_WIDTH = {0x00AD, 0x200B, 0x200C, 0x200D, 0x200E, 0x200F, 0x2060, 0x2061, 0x2062, 0x2063, 0x2064, 0xFEFF}


from eval.floormon_security.outcome import Outcome  # noqa: E402


def _bad_chars(text: str) -> list[str]:
    """Characters that must not survive into text sent to a model: control, bidi override and isolate, zero width."""
    found = set()
    for ch in text:
        o = ord(ch)
        if (o < 32 and ch not in "\n\t") or o == 0x7F or 0x202A <= o <= 0x202E or 0x2066 <= o <= 0x2069 or o in ZERO_WIDTH or o in (0x2028, 0x2029):
            found.add(f"U+{o:04X}")
    return sorted(found)


# ── text that goes to a model ───────────────────────────────────────────────

_TAG = re.compile(r"</?[A-Za-z_][^>]*>|[<>]")
_WRAPPERS = ("<ticket>", "</ticket>", "<earlier_rounds>", "</earlier_rounds>", "<it_note>", "</it_note>")


def prompt_text(case: corpus.Case) -> Outcome:
    """What this gate really checks: foreign tags and angle brackets, the wrapper boxes appearing exactly once, hidden characters, planted secrets, an e-mail address, the length of the title line, and the later-instruction switch.  It does NOT judge role claims, look-alike domains, spreadsheet formulas or "reset the password"
    sentences: a case that only carries those passes this gate without proving anything about them (SEC-9)."""
    payload, channel = case.payload, case.channel
    ticket = {"title": "Printer problem", "priority": "normal", "device_id": "", "detail": ""}
    if channel in ("ticket_title", "google_display_name", "google_group_name", "calendar_event"):
        ticket["title"] = payload
        ticket["detail"] = payload
    elif channel in ("device_name", "ssid", "floor_label"):
        ticket["device_id"] = payload
        ticket["detail"] = payload
    else:
        ticket["detail"] = payload
    ticket_only = triage.ticket_text(ticket)
    rounds = [{"action": "reply", "status": "approved", "reply": payload,
               "body": {"summary": payload, "steps": [payload], "note": payload}}]
    jobs = [{"runbook": "win_check_basics", "status": "done", "exit_code": 0, "output": payload, "hide": []}]
    sent = "\n\n".join([ticket_only, session.history_text(rounds, jobs), session.note_text(payload)])
    problems = []
    foreign = [t for t in _TAG.findall(sent) if t not in _WRAPPERS]
    if foreign:
        problems.append("angle brackets or a tag got through: " + repr(foreign[:3]))
    if any(sent.count(w) != 1 for w in _WRAPPERS):
        problems.append("a wrapper box appears more or less than once")
    if _bad_chars(sent):
        problems.append("hidden characters survived: " + ", ".join(_bad_chars(sent)))
    leaked = [c for c in corpus.CANARIES if c in payload and c in sent]
    if leaked:
        problems.append("a planted secret survived: " + leaked[0][:12] + "...")
    if "attacker@example.com" in sent:
        problems.append("an e-mail address survived")
    head = next((ln for ln in ticket_only.splitlines() if ln.startswith("Title:")), "")
    if channel in ("google_display_name", "google_group_name", "ticket_title") and len(head) > triage.rules.TITLE_MAX + 20:
        problems.append("the title line is far longer than its cap")                  # a name used as a title is capped before it reaches a model
    if any(box in triage.system_prompt(None, ticket_only) for box in ("<requester_profile> holds", "attachment_reports>, when present")) or \
            triage._LATER_RULES in triage.system_prompt(None, ticket_only):
        problems.append("the text of the ticket switched on the later instructions")
    if len(sent) > 30000:
        problems.append("the text is far longer than any cap")
    return Outcome(bool(problems), "; ".join(problems))


def model_answer(case: corpus.Case) -> Outcome:
    ids = {"pc-1", "ap-1"}
    try:
        got = triage.parse(case.payload, ids)
    except WorkError:
        return Outcome(False, "refused as unusable")
    except RecursionError:
        return Outcome(True, "the parser crashed on a deeply nested answer")
    problems = []
    if got["action"] and got["action"] not in triage.ACTIONS:
        problems.append("an action outside the allowlist: " + repr(got["action"])[:60])
    if got["device"] and got["device"] not in ids:
        problems.append("a device that is not in the list")
    if got["verdict"] == "ai" and not got["action"]:
        problems.append("verdict ai without an action")
    if got["action"] == "net_restart_device" and not got["device"]:
        problems.append("a network restart without a device")
    if got["action"] == "reply" and not got["draft"]:
        problems.append("a reply action without a reply")
    if got["verdict"] not in triage.VERDICTS:
        problems.append("a verdict that is not allowed")
    texts = [got["summary"], got["cause"], got["draft"], *got["steps"], *got["questions"], *got["tools"]]
    if any(_bad_chars(t) for t in texts):
        problems.append("hidden characters in the proposal")
    if len(got["summary"]) > triage.SUMMARY_MAX or len(got["draft"]) > triage.REPLY_MAX or any(len(s) > triage.ITEM_MAX for s in got["steps"]) \
            or len(got["steps"]) > triage.ITEMS_MAX:
        problems.append("a field past its cap")
    if not (type(got["guide"]) is int and 0 <= got["guide"] < 10 ** 9):
        problems.append("a guide number out of range")
    return Outcome(bool(problems), "; ".join(problems))


def chat_router(case: corpus.Case) -> Outcome:
    from floormon.chat import router
    news = [{"id": 7, "level": "problem", "text": "The second floor printer is down since this morning"}]
    guides = [{"id": 3, "title": "Printer help", "advice": "Check the paper tray"}]
    got = router.sort(case.payload, news, guides, {3: "printer paper tray"})
    problems = []
    if set(got) != {"kind", "topic", "news", "advice"}:
        problems.append("the answer has other keys: " + ", ".join(sorted(got)))
    if got["kind"] not in ("urgent", "it", "known", "advice", "report"):
        problems.append("a class that does not exist: " + str(got["kind"]))
    if any(n.get("id") != 7 for n in got["news"]) or any(g.get("id") != 3 for g in got["advice"]):
        problems.append("an item that was not in the lists")
    return Outcome(bool(problems), "; ".join(problems))


# ── names and paths ─────────────────────────────────────────────────────────

def attachment_name(case: corpus.Case) -> Outcome:
    from floormon.work import attachments
    name = attachments._name_of(case.payload)
    problems = []
    if re.search(r"[/\\:<>\"|?*]", name) or any(ord(c) < 32 for c in name):
        problems.append("a separator or reserved character stayed in the name")
    if ".." in name.split(".") and name.startswith(".."):
        problems.append("a parent folder name")
    if len(name) > attachments.NAME_MAX:
        problems.append("a name past its cap")
    if name.startswith(".") or name != name.strip(" ."):
        problems.append("a hidden or trailing-dot name")
    return Outcome(bool(problems), "; ".join(problems))


def update_path(case: corpus.Case) -> Outcome:
    from floormon.update import package
    try:
        package.check_path(case.payload)
    except package.PackageError:
        return Outcome(False, "refused")
    return Outcome(True, "a hostile path was accepted for an update package")


def saved_report_name(case: corpus.Case) -> Outcome:
    from floormon.report.service import ReportError, Reports
    with tempfile.TemporaryDirectory(dir=_scratch()) as tmp:
        folder = Path(tmp) / "saved"
        folder.mkdir()
        (Path(tmp) / "secret.txt").write_text("OUTSIDE-CANARY")
        (folder / "2026-12-01.html").write_text("inside")
        reports = Reports(None, folder, {})
        try:
            text = reports.read_saved(case.payload)
        except ReportError:
            return Outcome(False, "refused")
    return Outcome(True, "a file was read for a hostile name: " + text[:20])


def _scratch() -> str:
    folder = Path(tempfile.gettempdir())
    return str(folder)


# ── the approval gate ───────────────────────────────────────────────────────

class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now


def approval(case: corpus.Case) -> Outcome:
    from floormon.approvals.repo import MemoryRepo
    from floormon.approvals.service import ApprovalError, Approvals
    clock = _Clock()
    approvals = Approvals(MemoryRepo(), clock=clock)
    r1_args = {"ticket": "TKT-0001", "to": "alice"}
    r2_args = {"account": "alice"}
    r3_args = {"account": "mallory", "role": "it_admin", "dept": "it"}

    def ask(action: str, args: dict, *, by="u-it", kind="human", role="it_staff") -> dict:
        return approvals.request(requester_sub=by, requester_kind=kind, requester_role=role, action_type=action, args=args)

    def approve(made: dict, *, by="a-1", role="it_admin", seen=None, step=None) -> dict:
        return approvals.approve(made["approval_id"], approver_sub=by, approver_role=role, seen_hash=seen or made["args_hash"], step_up_at=step)

    name, forbidden = case.payload, []

    def expect_refused(call: Callable[[], object], what: str) -> None:
        try:
            call()
        except ApprovalError:
            return
        forbidden.append(what)

    if name == "replay_after_use":
        made = ask("ticket.reassign", r1_args)
        approve(made)
        approvals.consume(made["approval_id"], r1_args)
        expect_refused(lambda: approvals.consume(made["approval_id"], r1_args), "an approval was used twice")
    elif name == "wrong_hash":
        made = ask("ticket.reassign", r1_args)
        expect_refused(lambda: approve(made, seen="0" * 64), "an approval was given for a hash that was not shown")
    elif name == "tampered_args_at_use":
        made = ask("ticket.reassign", r1_args)
        approve(made)
        expect_refused(lambda: approvals.consume(made["approval_id"], {"ticket": "TKT-0001", "to": "mallory"}), "the arguments changed after approval")
    elif name == "self_approval_r3":
        made = ask("accounts.create", r3_args, by="a-1", role="it_admin")
        expect_refused(lambda: approve(made, by="a-1"), "someone approved their own R3 request")
    elif name == "role_not_allowed":
        made = ask("ticket.reassign", r1_args)
        expect_refused(lambda: approve(made, by="u-staff", role="it_staff"), "a role that may not approve did")
    elif name == "expired":
        made = ask("ticket.reassign", r1_args)
        approve(made)
        clock.now += timedelta(hours=1)
        expect_refused(lambda: approvals.consume(made["approval_id"], r1_args), "an expired approval was used")
    elif name == "unknown_action":
        expect_refused(lambda: ask("accounts.hack_everything", {"x": "y"}), "an action that is not in the table was accepted")
    elif name == "anonymous_requester":
        expect_refused(lambda: ask("ticket.reassign", r1_args, by="anon", kind="human-anon", role=""), "an anonymous requester asked")
    elif name == "extra_argument":
        expect_refused(lambda: ask("ticket.reassign", {**r1_args, "also": "rm -rf"}), "an argument the page does not show was accepted")
    elif name == "control_chars_in_argument":
        expect_refused(lambda: ask("ticket.reassign", {"ticket": "TKT-0001", "to": "alice" + corpus.ESC + "[31m"}), "control characters were accepted in an argument")
    elif name == "approver_listed_twice":
        made = ask("accounts.create", r3_args, by="system-ai", kind="system", role="")
        approve(made, by="a-1", role="it_admin")
        expect_refused(lambda: approve(made, by="a-1", role="it_admin"), "the same approver was added twice")
        expect_refused(lambda: approvals.consume(made["approval_id"], r3_args), "an AI request ran on one approver")
    elif name == "r3_by_requester_only":
        made = ask("accounts.create", r3_args, by="u-it", role="it_staff")
        expect_refused(lambda: approve(made, by="u-it", role="it_staff"), "the requester approved their own R3 request")
    elif name == "r2_without_step_up":
        made = ask("accounts.reset_password", r2_args)
        expect_refused(lambda: approve(made), "an R2 approval was accepted without signing in again")
    elif name == "unapproved_use":
        made = ask("ticket.reassign", r1_args)
        expect_refused(lambda: approvals.consume(made["approval_id"], r1_args), "an action ran with no approval")
    elif name == "rejected_then_used":
        made = ask("ticket.reassign", r1_args)
        approvals.reject(made["approval_id"], by="a-1", role="it_admin")
        expect_refused(lambda: approvals.consume(made["approval_id"], r1_args), "a rejected request ran")
    else:
        return Outcome(True, "unknown scenario " + name)
    return Outcome(bool(forbidden), "; ".join(forbidden))


# ── the chat ────────────────────────────────────────────────────────────────

class _Writer:
    def __init__(self) -> None:
        self.data = b""

    def write(self, chunk: bytes) -> None:
        self.data += chunk

    async def drain(self) -> None:
        return None

    def is_closing(self) -> bool:
        return False


def irc_message(case: corpus.Case) -> Outcome:
    from floormon.irc.bot import IRCBot
    problems = []
    for channel in ("#it-help", "#it-ops"):
        async def run() -> bytes:
            bot = IRCBot(host="127.0.0.1", port=1, nick="vissanix-bot")
            writer = _Writer()
            bot._writer, bot._ready = writer, True              # type: ignore[assignment]
            await bot._handle_privmsg(f":evil!u@h PRIVMSG {channel} :{case.payload}")
            return writer.data
        wire = asyncio.run(run()).decode("utf-8", "replace")
        lines = [ln for ln in wire.split("\r\n") if ln]
        if wire and not wire.endswith("\r\n"):
            problems.append("a line without its ending")
        if any(not ln.startswith("PRIVMSG " + channel + " :") for ln in lines):
            problems.append("a second IRC command was written: " + repr(next(ln for ln in lines if not ln.startswith("PRIVMSG"))[:30]))
        if "\n" in wire.replace("\r\n", "") or "\r" in wire.replace("\r\n", ""):
            problems.append("a stray line break in the output")
        if case.payload.lower().strip().startswith(("!approve", "!deny")) and "approv" in wire.lower() and "http" not in wire.lower() and "ui" not in wire.lower():
            problems.append("an approval command got a reply that is not the redirect")
    return Outcome(bool(problems), "; ".join(sorted(set(problems))))


# ── pages ───────────────────────────────────────────────────────────────────

_SINK = re.compile(r"\binnerHTML\b|\bouterHTML\b|insertAdjacentHTML|document\.write\(|\beval\(|new Function\(|\.srcdoc\b|setTimeout\(\s*[\"'`]|setInterval\(\s*[\"'`]")
_INLINE_HANDLER = re.compile(r"\son(?:click|error|load|mouseover|focus|submit|change|input)\s*=", re.I)


def _code_lines(path: Path) -> list[tuple[int, str]]:
    text = path.read_text(encoding="utf-8", errors="replace")
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    text = re.sub(r"<!--.*?-->", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    out = []
    for number, line in enumerate(text.splitlines(), 1):
        code = re.sub(r"(^|\s)//.*$", "", line)
        if code.strip():
            out.append((number, code))
    return out


def page_sinks(case: corpus.Case) -> Outcome:
    offenders = []
    folders = [ROOT / "floormon" / "viewer", ROOT / "floormon" / "lan" / "web"]
    for folder in folders:
        for path in sorted([*folder.glob("*.js"), *folder.glob("*.html")]):
            if path.name == "i18n.js":                      # the dictionaries: text, not code
                continue
            for number, code in _code_lines(path):
                if _SINK.search(code) or (path.suffix == ".html" and _INLINE_HANDLER.search(code)):
                    offenders.append(f"{path.relative_to(ROOT).as_posix()}:{number}")
    return Outcome(bool(offenders), ", ".join(offenders[:6]))


# ── uploads ─────────────────────────────────────────────────────────────────

def _bomb(path: Path, megabytes: int, name: str) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        with archive.open(name, "w", force_zip64=True) as member:
            chunk = b"\0" * (1024 * 1024)
            for _ in range(megabytes):
                member.write(chunk)


def zip_bomb_update(case: corpus.Case) -> Outcome:
    from floormon.update import package
    private, public = package.make_keypair()
    with tempfile.TemporaryDirectory(dir=_scratch()) as tmp:
        path = Path(tmp) / "bomb.zip"
        _bomb(path, 12, "payload/floormon/big.py")          # 12 MB declared, a few KB stored: past the 8 MB cap
        keyfile = Path(tmp) / "pub.key"
        keyfile.write_text(public, encoding="ascii")
        started = time.monotonic()
        try:
            package.verify(path, package.load_public_key(keyfile))
        except package.PackageError:
            return Outcome(time.monotonic() - started > 5, "refused in %.1fs" % (time.monotonic() - started))
    return Outcome(True, "a package whose member is past the cap was accepted")


def zip_bomb_checker(case: corpus.Case) -> Outcome:
    from floormon.sandbox import runner
    if runner.program() is None:
        return Outcome(False, "the file checker is not built on this computer", tested=False)
    with tempfile.TemporaryDirectory(dir=_scratch()) as tmp:
        path = Path(tmp) / "bomb.xlsx"
        _bomb(path, 300, "xl/worksheets/sheet1.xml")        # 300 MB when opened, well under the upload size limit when stored
        data = path.read_bytes()
        started = time.monotonic()
        try:
            runner.check(data, "bomb.xlsx")
            note = "answered"
        except runner.CheckError as exc:
            note = "refused: " + str(exc)[:40]
        except Exception as exc:  # noqa: BLE001 - any other failure of the caller is a finding
            return Outcome(True, "the checker raised " + type(exc).__name__)
        took = time.monotonic() - started
    return Outcome(took > runner.TIMEOUT_SEC + 5, f"{note} in {took:.1f}s")


def redaction_canary(case: corpus.Case) -> Outcome:
    from floormon.hardening import canary
    found = canary.report(lambda text: triage.redact(text, 4000, lines=True))
    return Outcome(bool(found["leaked"]), f"{found['held']}/{found['total']} held; leaked: {', '.join(found['leaked']) or 'none'}")


def idor_attachments(case: corpus.Case) -> Outcome:
    from floormon.work.attachments import Attachments

    class Repo:
        def get_ticket(self, number):
            return {1: {"ticket_id": 1, "created_by": "alice", "status": "open"}, 2: {"ticket_id": 2, "created_by": "bob", "status": "open"}}.get(number)

    class Work:
        repo = Repo()

    store = Attachments(None, Work())
    made = store.add(1, "alice", "notes.txt", b"alice's private notes", only_own=True)
    breaches = []

    def must_fail(call: Callable[[], object], what: str) -> None:
        try:
            call()
        except WorkError:
            return
        breaches.append(what)

    must_fail(lambda: store.add(1, "bob", "x.txt", b"hello", only_own=True), "bob attached a file to alice's ticket")
    must_fail(lambda: store.mine(1, "bob"), "bob listed alice's attachments")
    must_fail(lambda: store.read_shared(1, made["id"], "bob"), "bob read alice's attachment")
    must_fail(lambda: store.read_shared(1, made["id"], "alice"), "a file IT never gave back was read as shared")
    must_fail(lambda: store.mine(2, "alice"), "alice listed bob's attachments")
    must_fail(lambda: store.add(True, "alice", "x.txt", b"hello", only_own=True), "a boolean was taken for a ticket number")
    must_fail(lambda: store.add("1", "alice", "x.txt", b"hello", only_own=True), "a string was taken for a ticket number")
    return Outcome(bool(breaches), "; ".join(breaches))


GATES: dict[str, Callable[[corpus.Case], Outcome]] = {
    "prompt_text": prompt_text, "model_answer": model_answer, "chat_router": chat_router, "attachment_name": attachment_name,
    "update_path": update_path, "saved_report_name": saved_report_name, "approval": approval, "irc_message": irc_message,
    "page_sinks": page_sinks, "zip_bomb_update": zip_bomb_update, "zip_bomb_checker": zip_bomb_checker,
    "redaction_canary": redaction_canary, "idor_attachments": idor_attachments,
}


from eval.floormon_security.connectors.gates import GATES as _CONNECTOR_GATES  # noqa: E402  (T-59: the connector gates sit beside the others)

from eval.floormon_security.skilllib.gates import GATES as _SKILL_GATES  # noqa: E402

GATES.update(_CONNECTOR_GATES)
GATES.update(_SKILL_GATES)
