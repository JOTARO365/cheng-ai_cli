"""The test cases: what a person does to a workbook, and what could be done about it.

Damage is done by a real Excel (paste values over formulas, clear cells, type text), so the
files carry what Excel writes: shared formulas, a calculation chain, cached values.  File
corruption is done to the bytes.
"""
from __future__ import annotations

import io
import random
import re
import struct
import zipfile
from dataclasses import dataclass, field


@dataclass
class Case:
    id: str
    model: str
    what: str                                   # in words
    expect: str                                 # "restore" | "partly" | "none" (what a good tool should manage)
    actions: list = field(default_factory=list)  # for worker.ps1 "damage"
    damaged: list = field(default_factory=list)  # [(sheet, address)] that lost a formula
    password: str = ""


def cells_in(truth: dict, sheet: str, first: str, last: str) -> list[tuple[str, str]]:
    """Formula cells of the original inside a rectangle (A1 style, both ends included)."""
    def split(a):
        m = re.match(r"([A-Z]+)(\d+)$", a)
        col = 0
        for ch in m.group(1):
            col = col * 26 + ord(ch) - 64
        return col, int(m.group(2))
    (c1, r1), (c2, r2) = split(first), split(last)
    found = []
    for addr, cell in truth[sheet].items():
        c, r = split(addr)
        if cell["f"] and c1 <= c <= c2 and r1 <= r <= r2:
            found.append((sheet, addr))
    return found


def _one(op: str, cells: list[tuple[str, str]], **more) -> list[dict]:
    return [{"op": op, "sheet": s, "range": a, **more} for s, a in cells]


def _case(case_id, model, what, expect, truth, op, cells, **more) -> Case:
    return Case(case_id, model, what, expect, _one(op, cells, **more), list(cells))


def damage_cases(truth: dict[str, dict]) -> list[Case]:
    rng = random.Random(11)
    out: list[Case] = []
    T = truth

    def pick(model, sheet, first, last, n):
        pool = cells_in(T[model], sheet, first, last)
        return rng.sample(pool, n)

    # ── low: one order form ───────────────────────────────────────────
    S = "ใบสั่งซื้อ"
    t = T["low"]
    out += [
        _case("L1", "low", "one total typed over, in the middle of its column", "restore", t, "values", [(S, "D6")]),
        _case("L2", "low", "three cells in different places typed over", "restore", t, "values",
              [(S, "D3"), (S, "D8"), (S, "E5")]),
        _case("L3", "low", "four cells in a row typed over", "restore", t, "values", cells_in(t, S, "D4", "D7")),
        _case("L4", "low", "the first cell of a column typed over", "partly", t, "values", [(S, "D2")]),
        _case("L5", "low", "the last cell of a column typed over", "partly", t, "values", [(S, "D11")]),
        _case("L6", "low", "the SUM total typed over", "partly", t, "values", [(S, "D12")]),
        _case("L7", "low", "the whole column typed over", "none", t, "values", cells_in(t, S, "D2", "D11")),
        _case("L8", "low", "one cell cleared (empty)", "restore", t, "clear", [(S, "D6")]),
        _case("L9", "low", "three cells in a row cleared", "restore", t, "clear", cells_in(t, S, "D4", "D6")),
        _case("L10", "low", "one cell replaced by the word 'none'", "restore", t, "text", [(S, "D6")], text="none"),
    ]
    # ── medium: monthly sales, three sheets ────────────────────────────
    D, R = "ข้อมูล", "สรุป"
    t = T["medium"]
    out += [
        _case("M1", "medium", "one revenue cell (prices from another sheet) typed over", "restore", t, "values", [(D, "G6")]),
        _case("M2", "medium", "four cells in four columns typed over", "restore", t, "values",
              [(D, "H4"), (D, "J9"), (D, "M7"), (D, "L5")]),
        _case("M3", "medium", "five cells in a row of one column typed over", "restore", t, "values", cells_in(t, D, "I4", "I8")),
        _case("M4", "medium", "the first cell of a growth column typed over", "partly", t, "values", [(D, "K3")]),
        _case("M5", "medium", "a totals cell in a row of totals typed over", "restore", t, "values", [(D, "H14")]),
        _case("M6", "medium", "three summary cells (lookups, INDEX/MATCH) typed over", "none", t, "values",
              [(R, "B4"), (R, "B5"), (R, "B7")]),
        _case("M7", "medium", "the whole revenue column typed over", "none", t, "values", cells_in(t, D, "G2", "G13")),
        _case("M8", "medium", "one cell cleared", "restore", t, "clear", [(D, "I6")]),
        _case("M9", "medium", "three cells in a row cleared", "restore", t, "clear", cells_in(t, D, "H3", "H5")),
        _case("M10", "medium", "one cell replaced by text", "restore", t, "text", [(D, "J6")], text="?"),
    ]
    # ── high: six sheets, thousands of formulas ────────────────────────
    O, MS, TB, DB = "คำสั่งซื้อ", "สรุปรายเดือน", "ตาราง", "แดชบอร์ด"
    t = T["high"]
    out += [
        _case("H1", "high", "one order line total typed over", "restore", t, "values", [(O, "F150")]),
        _case("H2", "high", "ten cells scattered over the order sheet typed over", "restore", t, "values",
              pick("high", O, "E2", "M301", 10)),
        _case("H3", "high", "eleven cells in a row of one column typed over", "restore", t, "values", cells_in(t, O, "F100", "F110")),
        _case("H4", "high", "about one formula in ten typed over, at random", "restore", t, "values",
              pick("high", O, "E2", "M301", 270)),
        _case("H5", "high", "a cell of a table's calculated column typed over", "restore", t, "values", [(TB, "D5")]),
        _case("H6", "high", "the array formula typed over", "none", t, "values", [(MS, "B18")]),
        _case("H7", "high", "one SUMIFS cell of the monthly summary typed over", "restore", t, "values", [(MS, "B6")]),
        _case("H8", "high", "the whole total column typed over", "none", t, "values", cells_in(t, O, "J2", "J301")),
        _case("H9", "high", "the first and the last cell of a lookup column typed over", "partly", t, "values",
              [(O, "E2"), (O, "E301")]),
        _case("H10", "high", "five scattered cells cleared", "restore", t, "clear", pick("high", O, "E2", "M301", 5)),
        _case("H11", "high", "ten cells in a row cleared", "restore", t, "clear", cells_in(t, O, "H200", "H209")),
        _case("H12", "high", "a dashboard cell (INDEX/MATCH) typed over", "none", t, "values", [(DB, "B5")]),
    ]
    # ── nothing wrong: the tool must not invent a job ──────────────────
    for model in ("low", "medium", "high"):
        out.append(Case(f"{model[0].upper()}0", model, "nothing damaged", "none"))
    return out


# ── files that will not open ─────────────────────────────────────────────

def _rewrite(data: bytes, change) -> bytes:
    """A copy of the zip with *change(name, content) -> content | None* applied to each part."""
    src, out = zipfile.ZipFile(io.BytesIO(data)), io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for info in src.infolist():
            content = change(info.filename, src.read(info.filename))
            if content is not None:
                z.writestr(info.filename, content)
    return out.getvalue()


def corruptions(data: bytes) -> list[tuple[str, str, bytes, str]]:
    """(id, what, bytes, file name) for a workbook that is whole to begin with."""
    rng = random.Random(5)
    z = zipfile.ZipFile(io.BytesIO(data))
    sheet = next(n for n in z.namelist() if n.startswith("xl/worksheets/sheet"))
    at = data.index(sheet.encode()) + len(sheet) + 40               # inside the first part's data
    flipped = bytearray(data)
    flipped[at + 60] ^= 0xFF
    crc = bytearray(data)
    start = crc.index(b"PK\x01\x02")                                 # the first central entry's crc
    crc[start + 16:start + 20] = struct.pack("<I", 0xDEADBEEF)
    return [
        ("C1", "cut in half", data[: len(data) // 2], "a.xlsx"),
        ("C2", "the last 30 bytes missing (the table of contents)", data[:-30], "a.xlsx"),
        ("C3", "one damaged byte inside a sheet", bytes(flipped), "a.xlsx"),
        ("C4", "workbook.xml removed", _rewrite(data, lambda n, c: None if n == "xl/workbook.xml" else c), "a.xlsx"),
        ("C5", "a sheet with a tag left open", _rewrite(
            data, lambda n, c: c.replace(b"</sheetData>", b"") if n == sheet else c), "a.xlsx"),
        ("C6", "a wrong checksum on the first part", bytes(crc), "a.xlsx"),
        ("C7", "all zero bytes", b"\0" * len(data), "a.xlsx"),
        ("C8", "a text file named .xlsx", "ไม่ใช่ไฟล์ Excel\n".encode("utf-8") * 50, "a.xlsx"),
        ("C9", "[Content_Types].xml removed", _rewrite(data, lambda n, c: None if n == "[Content_Types].xml" else c), "a.xlsx"),
        ("C10", "the shared strings removed", _rewrite(data, lambda n, c: None if n == "xl/sharedStrings.xml" else c), "a.xlsx"),
        ("C11", "an empty file", b"", "a.xlsx"),
        ("C12", "a sheet cut off in the middle of its XML", _rewrite(
            data, lambda n, c: c[: len(c) // 2] if n == sheet else c), "a.xlsx"),
    ]
