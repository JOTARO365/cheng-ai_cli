"""Google Sheets connector (T-57).  Scope: spreadsheets.readonly for read/export; `append_row` needs `spreadsheets` and so stays a separate, approved
write.  The backend is injected: `SheetsSim` here, a real HTTP backend (behind connectors/rest/guard.py) later.  Cell text is DATA: it is returned to the
run as text and marks the run as having read private data, which closes every action that sends out of the organisation."""
from __future__ import annotations

import re
from typing import Any, Protocol

from floormon.connectors.core.spec import ActionSpec, Connector, ConnectorError

SCOPE_READ = "https://www.googleapis.com/auth/spreadsheets.readonly"
SCOPE_WRITE = "https://www.googleapis.com/auth/spreadsheets"
_RANGE = re.compile(r"[A-Za-z0-9_ ]{1,60}!?[A-Z]{0,3}[0-9]{0,6}(:[A-Z]{1,3}[0-9]{1,6})?")
CELLS_MAX, CELL_MAX = 5000, 2000


class Backend(Protocol):
    def values(self, sheet_id: str, rng: str, credential: str) -> list[list[str]]: ...
    def append(self, sheet_id: str, row: list[str], credential: str) -> None: ...


class SheetsConnector(Connector):
    def __init__(self, backend: Backend, sheet_ids: frozenset[str]) -> None:
        super().__init__("google_sheets", {
            "read": ActionSpec("read", "read", reads_private=True, args=frozenset({"sheet", "range"})),
            "export": ActionSpec("export", "read", reads_private=True, args=frozenset({"sheet", "range"})),
            "append": ActionSpec("append", "write", args=frozenset({"sheet", "row"})),
        })
        self._b, self._sheets = backend, sheet_ids                     # only sheets the owner listed: no other id is ever sent to Google

    def _sheet(self, args: dict) -> str:
        sheet = args.get("sheet")
        if sheet not in self._sheets:
            raise ConnectorError("sheet_not_listed")
        return sheet

    def run(self, action: str, args: dict[str, Any], credential: str) -> Any:
        sheet = self._sheet(args)
        if action in ("read", "export"):
            rng = args.get("range", "")
            if not isinstance(rng, str) or not _RANGE.fullmatch(rng):
                raise ConnectorError("bad_range")
            rows = [[str(c)[:CELL_MAX] for c in r] for r in self._b.values(sheet, rng, credential)]
            if sum(len(r) for r in rows) > CELLS_MAX:
                raise ConnectorError("too_big")
            return {"rows": rows, "as": "data"} if action == "read" else {"csv": "\n".join(",".join('"' + c.replace('"', '""') + '"' for c in r) for r in rows)}
        row = args.get("row")
        if not isinstance(row, list) or not row or len(row) > 50 or not all(isinstance(c, str) and len(c) <= CELL_MAX for c in row):
            raise ConnectorError("bad_row")
        if row and any(c[:1] in "=+-@" for c in row):                       # a cell that starts like a formula would be run by the sheet
            raise ConnectorError("formula_not_allowed")
        self._b.append(sheet, row, credential)
        return {"appended": 1}
