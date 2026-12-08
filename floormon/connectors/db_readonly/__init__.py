"""Read-only database connector with FIXED queries (T-113).  The model never writes SQL: a person writes each query once (name, SQL with :named parameters, the type of
each parameter, a row limit), the connector checks that text when it starts, and a run can only say WHICH query and WITH WHICH values.  Values are always bound as parameters,
never put into the text.  The rows come back as text and mark the run as having read private data (so nothing can be sent out afterwards).

This is a second fence, not the first: the account the runner connects with must be able to SELECT only from the views it needs.  The runner here for SQLite opens the file
read-only; a PostgreSQL runner (read-only transaction, SELECT-only role) is NOT written yet."""
from __future__ import annotations

import re
import sqlite3
import time
from datetime import date
from typing import Any, Protocol

from floormon.connectors.core.spec import ActionSpec, Connector, ConnectorError

_NAME = re.compile(r"[a-z][a-z0-9_]{1,40}")
_PARAM = re.compile(r"(?<![:\w]):([a-z][a-z0-9_]{0,30})\b")
_FORBIDDEN = re.compile(r"(?i)\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|attach|detach|pragma|vacuum|replace|merge|call|exec|execute|copy|into|"
                        r"pg_\w+|nextval|setval|lo_\w+|dblink|load_extension|sqlite_\w+|information_schema|set|begin|commit|rollback)\b")
TYPES = ("int", "text", "date")
TEXT_MAX, CELL_MAX, ROWS_CAP = 64, 500, 500
_TEXT_OK = re.compile(r"[\w฀-๿ .@/#:+\-]{1,64}")


class Runner(Protocol):
    def run(self, sql: str, params: dict[str, Any], max_rows: int) -> tuple[list[str], list[tuple]]: ...


QUERY_SECONDS = 5.0


class SqliteRunner:
    """Opens the file READ-ONLY (the database itself refuses a write), one short connection per call."""

    def __init__(self, path: str) -> None:
        from urllib.parse import quote
        self._uri = f"file:{quote(str(path).replace(chr(92), '/'), safe='/:')}?mode=ro"          # a # or ? or space in the folder name must not end the path

    def run(self, sql: str, params: dict[str, Any], max_rows: int) -> tuple[list[str], list[tuple]]:
        con = sqlite3.connect(self._uri, uri=True, timeout=3)
        try:
            con.execute("PRAGMA query_only = ON")
            deadline = time.monotonic() + QUERY_SECONDS
            con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 20_000)      # a query that runs too long is stopped by the engine (the 3 s above is only the lock wait)
            cur = con.execute(sql, params)
            cols = [d[0] for d in cur.description or []]
            return cols, cur.fetchmany(max_rows + 1)
        finally:
            con.close()


def check_query(name: object, q: object) -> dict:
    """The text of one query, checked when the connector starts.  Raises ConnectorError("bad_query") for anything that is not a plain single SELECT."""
    if not isinstance(name, str) or not _NAME.fullmatch(name) or not isinstance(q, dict) or set(q) - {"sql", "params", "max_rows"}:
        raise ConnectorError("bad_query")
    sql, declared, rows = q.get("sql"), q.get("params", {}), q.get("max_rows", 100)
    if not isinstance(sql, str) or not isinstance(declared, dict) or type(rows) is not int or not 1 <= rows <= ROWS_CAP:
        raise ConnectorError("bad_query")
    flat = " ".join(sql.split())
    if not re.match(r"(?i)select\b", flat) or ";" in flat or "--" in flat or "/*" in flat or _FORBIDDEN.search(flat):
        raise ConnectorError("bad_query")
    if flat.count("'") % 2 or "\\" in flat or "$" in flat or "?" in flat:
        raise ConnectorError("bad_query")                              # a quote left open, an escape, a numbered or positional placeholder
    used = set(_PARAM.findall(flat))
    if used != set(declared) or any(not _NAME.fullmatch(k) or v not in TYPES for k, v in declared.items()):
        raise ConnectorError("bad_query")
    return {"sql": flat, "params": dict(declared), "max_rows": rows}


def _cell(value: Any) -> str:
    """A cell as text with secrets, mail addresses, phone and ID numbers and addresses taken out (the same cleaning as text sent to a model).  Money amounts and plain numbers stay."""
    from floormon.hardening.redaction import scrub as hide_secrets
    from floormon.work.triage import redact
    return "" if value is None else redact(hide_secrets(str(value)[:CELL_MAX]), CELL_MAX)


def _value(kind: str, v: Any) -> Any:
    if kind == "int":
        if type(v) is not int or abs(v) > 2**53:
            raise ConnectorError("bad_param")
        return v
    if kind == "text":
        if not isinstance(v, str) or not _TEXT_OK.fullmatch(v):
            raise ConnectorError("bad_param")
        return v
    try:
        if not isinstance(v, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            raise ValueError
        return date.fromisoformat(v).isoformat()
    except ValueError:
        raise ConnectorError("bad_param") from None


class DbQueryConnector(Connector):
    def __init__(self, runner: Runner, queries: dict[str, dict], connector_id: str = "db_readonly") -> None:
        super().__init__(connector_id, {"query": ActionSpec("query", "read", reads_private=True, args=frozenset({"name", "params"}))})
        if not isinstance(queries, dict) or not queries or len(queries) > 50:
            raise ConnectorError("bad_query")
        self._runner, self._queries = runner, {n: check_query(n, q) for n, q in queries.items()}

    def label(self, action: str, args: dict[str, Any]) -> str:
        name = args.get("name")
        return name if isinstance(name, str) and name in self._queries else "(not listed)"

    def names(self) -> list[str]:
        return sorted(self._queries)

    def run(self, action: str, args: dict[str, Any], credential: str) -> Any:
        q = self._queries.get(args.get("name")) if isinstance(args.get("name"), str) else None
        if q is None:
            raise ConnectorError("query_not_listed")
        given = args.get("params", {})
        if not isinstance(given, dict) or set(given) != set(q["params"]):
            raise ConnectorError("bad_param")
        bound = {k: _value(kind, given[k]) for k, kind in q["params"].items()}
        try:
            cols, rows = self._runner.run(q["sql"], bound, q["max_rows"])
        except ConnectorError:
            raise
        except Exception:  # noqa: BLE001 - the database's own message may hold data or a path; the caller gets a code
            raise ConnectorError("query_failed") from None
        cut = len(rows) > q["max_rows"]
        return {"columns": [str(c)[:64] for c in cols], "rows": [[_cell(c) for c in r] for r in rows[:q["max_rows"]]], "truncated": cut, "as": "data"}
