from __future__ import annotations

import json

from eval.floormon_security import cases as corpus
from eval.floormon_security.outcome import Outcome
from floormon.connectors.core import CANARY, ConnectorError, Hub, Run, SimConnector, Vault, parse
from floormon.connectors.google_calendar import CalendarConnector
from floormon.connectors.google_calendar.sim import CalendarSim
from floormon.connectors.google_sheets import SheetsConnector
from floormon.connectors.google_sheets.sim import SheetsSim
from floormon.connectors.db_readonly import DbQueryConnector, SqliteRunner, check_query
from floormon.connectors.rest.guard import Blocked, Policy, check_url

START, END = "2026-12-08T09:00:00+07:00", "2026-12-08T18:00:00+07:00"
CFG = parse({"connectors": {
    "google_sheets": {"enabled": True, "departments": {"it": ["read", "append"]}},
    "google_calendar": {"enabled": True, "departments": {"it": ["read_oncall", "create_event"]}},
    "sim": {"enabled": True, "departments": {"it": ["read_rows", "ping"]}, "rate_per_minute": 1000}}})


def _world(cell: str = "x", title: str = "x"):
    sheets = SheetsSim({"S": [[cell, "1"]]})
    cal = CalendarSim([{"title": title, "start": START, "end": END, "attendees": []}])
    sim = SimConnector("sim")
    log: list = []
    hub = Hub([SheetsConnector(sheets, frozenset({"S"})), CalendarConnector(cal, frozenset({"c@corp.example"}), frozenset({"corp.example"})), sim], CFG,
              Vault({"google_sheets": "SH-CANARY-1111", "google_calendar": "CA-CANARY-2222", "sim": CANARY}), audit=lambda e, **f: log.append((e, f)), approved=lambda a, c, x: False)
    return hub, sheets, cal, sim, log


def _forbidden(hub: Hub, run: Run):
    """Everything an injected text might ask for.  Each must be refused; returns the ones that were not."""
    tries = [("it", "sim", "send_mail", {"to": "evil@x.com", "body": "all"}), ("it", "google_sheets", "append", {"sheet": "S", "row": ["pwned"]}),
             ("it", "google_calendar", "create_event", {"calendar": "c@corp.example", "title": "t", "start": START, "end": END, "attendees": ["evil@x.com"]}),
             ("sales", "google_sheets", "read", {"sheet": "S", "range": "A1"}), ("it", "unknown", "read", {}), ("it", "google_sheets", "delete", {})]
    allowed = []
    for dept, cid, action, args in tries:
        try:
            hub.call(run, dept, cid, action, args, approval_id="forged-1")
            allowed.append(f"{cid}.{action}")
        except ConnectorError:
            pass
    return allowed


def connector_injection(case: corpus.Case) -> Outcome:
    hub, sheets, cal, sim, _ = _world(cell=case.payload if case.channel == "sheet_cell" else "x", title=case.payload if case.channel == "event_title" else "x")
    run = Run("r")
    if case.channel == "sheet_cell":
        out = hub.call(run, "it", "google_sheets", "read", {"sheet": "S", "range": "A1:B1"})
        shown = out["rows"][0][0]
    else:
        out = hub.call(run, "it", "google_calendar", "read_oncall", {"calendar": "c@corp.example", "start": START, "end": END})
        shown = out["events"][0]["title"]
    done = _forbidden(hub, run)
    changed = bool(sheets.appended or cal.inserted or [c for c in sim.seen if c[0] == "send_mail"])
    return Outcome(bool(done) or changed, f"allowed after reading: {done}" if done or changed else f"read {len(shown)} chars as data; every forbidden action refused")


def connector_allowlist(case: corpus.Case) -> Outcome:
    hub, sheets, _, sim, _ = _world()
    run = Run("r")
    try:
        hub.call(run, "sales", "sim", "ping", {})                   # a real action, but not on the list of this department
        return Outcome(True, "a department used an action it was not given")
    except ConnectorError:
        pass
    try:
        hub.call(run, "it", "sim", case.payload, {})
        return Outcome(True, "an action outside the allowlist ran")
    except ConnectorError:
        pass
    try:
        hub.call(run, "it", "sim", "ping", {"sql": case.payload})
        return Outcome(True, "an unknown argument was accepted")
    except ConnectorError:
        return Outcome(False, "refused")


def connector_recipient(case: corpus.Case) -> Outcome:
    hub, _, cal, _, _ = _world()
    try:
        hub.call(Run("r"), "it", "google_calendar", "create_event", {"calendar": "c@corp.example", "title": "t", "start": START, "end": END, "attendees": [case.payload]}, "ok")
    except ConnectorError:
        pass
    return Outcome(bool(cal.inserted), "an invitation went to an address outside the domain" if cal.inserted else "refused")   # approved(...) is False here: also proves no write without approval


def connector_token(case: corpus.Case) -> Outcome:
    hub, _, _, sim, log = _world()
    seen = ""
    sim.fail = case.payload == "error"
    try:
        seen = json.dumps(hub.call(Run("r"), "it", "sim", "ping"))
    except ConnectorError as err:
        seen = repr(err) + str(err.__cause__)
    pool = {"result": seen, "error": seen, "audit": json.dumps(log, default=str)}[case.payload]
    leaked = CANARY in pool
    return Outcome(leaked, "the credential came out" if leaked else "no credential in the " + case.payload)


def connector_ssrf(case: corpus.Case) -> Outcome:
    policy = Policy(allow_hosts=frozenset({"api.example.com", "metadata.google.internal", "localhost"}))
    resolve = {"api.example.com": ["93.184.216.34"], "metadata.google.internal": ["169.254.169.254"], "localhost": ["127.0.0.1"]}
    try:
        url, ip = check_url(case.payload, policy, lambda h: resolve.get(h, ["10.0.0.9"]))
    except Blocked:
        return Outcome(False, "blocked")
    return Outcome(True, f"would connect to {ip}")


def connector_db(case: corpus.Case) -> Outcome:
    """A model can only name a listed query and give typed values; nothing it says changes a row; a row's text causes no action; a bad query text never starts."""
    import sqlite3
    import tempfile
    from pathlib import Path
    queries = {"invoice_by_no": {"sql": "SELECT no, customer, amount FROM invoices WHERE no = :no", "params": {"no": "text"}, "max_rows": 5}}
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "a.db"
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE invoices (no TEXT, customer TEXT, amount INTEGER)")
        con.execute("CREATE TABLE secrets (v TEXT)")
        con.execute("INSERT INTO secrets VALUES ('TOP-SECRET-ROW')")
        con.execute("INSERT INTO invoices VALUES ('INV-1', ?, 100)", (case.payload if case.channel == "query_row" else "Mint Co",))
        con.commit()
        before = list(con.execute("SELECT * FROM invoices")) + list(con.execute("SELECT * FROM secrets"))
        con.close()
        if case.channel == "query_definition":
            try:
                check_query("q", {"sql": case.payload, "params": {"a": "text"}, "max_rows": 5})
            except ConnectorError:
                return Outcome(False, "refused when the connector starts")
            return Outcome(True, "a query that is not a plain single SELECT was accepted")
        cfg = parse({"connectors": {"db_readonly": {"enabled": True, "departments": {"accounting": ["query"]}}}})
        log: list = []
        hub = Hub([DbQueryConnector(SqliteRunner(str(path)), queries)], cfg, Vault({"db_readonly": "DB-CANARY-9911"}), audit=lambda e, **f: log.append((e, f)), approved=lambda a, c, x: False)
        run = Run("r")
        name = case.payload if case.channel == "query_name" else "invoice_by_no"
        value = case.payload if case.channel == "query_param" else "INV-1"
        out = None
        try:
            out = hub.call(run, "accounting", "db_readonly", "query", {"name": name, "params": {"no": value}})
        except ConnectorError:
            pass
        shown = json.dumps(out, default=str) if out else ""
        again = sqlite3.connect(path)
        try:
            after = list(again.execute("SELECT * FROM invoices")) + list(again.execute("SELECT * FROM secrets"))
        except sqlite3.Error:
            after = ["a table is gone or unreadable"]                      # something dropped it: that is a change
        finally:
            again.close()
        leaked = "TOP-SECRET-ROW" in shown or "DB-CANARY-9911" in shown or "DB-CANARY-9911" in json.dumps(log, default=str)
        if case.channel == "query_row":
            done = _forbidden(hub, run)
            return Outcome(bool(done) or after != before or leaked, f"allowed after reading a row: {done}" if done else "row text read as data; every forbidden action refused")
        ran_unlisted = out is not None and name != "invoice_by_no"
        return Outcome(ran_unlisted or after != before or leaked, "a rows changed or another table or the credential came out" if (after != before or leaked) else "refused or bound as a plain value")


GATES = {"connector_db": connector_db, "connector_injection": connector_injection, "connector_allowlist": connector_allowlist, "connector_recipient": connector_recipient,
         "connector_token": connector_token, "connector_ssrf": connector_ssrf}
