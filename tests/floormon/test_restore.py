"""
tests/floormon/test_restore.py
------------------------------
Putting back a typed-over Excel formula: which cells are offered, which formula, and
the new file.  Runs the real checker program; skipped until it is built
(``cargo build --release`` in native/filecheck).

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_restore.py -q
"""
from __future__ import annotations

import io
import re
import zipfile

import openpyxl
import pytest

from floormon.sandbox import runner

built = pytest.mark.skipif(runner.program() is None, reason="filecheck is not built")
SHEET1 = "xl/worksheets/sheet1.xml"


def workbook(cells: dict, *, title="งบเดือน", more=None) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = title
    for ref, value in cells.items():
        ws[ref] = value
    for name, extra in (more or {}).items():
        other = wb.create_sheet(name)
        for ref, value in extra.items():
            other[ref] = value
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def offered(data: bytes, sheet=0) -> dict:
    found = runner.propose(data)["sheets"]
    return {p["cell"]: p["formula"] for p in found[sheet]["proposals"]} if found else {}


def column(formula="=A{r}*B{r}", rows=range(2, 8), typed=None) -> dict:
    cells = {}
    for r in rows:
        cells[f"A{r}"], cells[f"B{r}"] = r, 10
        cells[f"C{r}"] = formula.format(r=r)
    cells.update(typed or {})
    return cells


@built
def test_the_formula_that_both_neighbours_agree_on_is_offered():
    data = workbook(column(typed={"C4": 1200}))
    report = runner.propose(data)
    assert report["proposed"] == 1 and report["sheets"][0]["name"] == "งบเดือน"
    assert report["sheets"][0]["proposals"] == [{"cell": "C4", "formula": "A4*B4", "value": "1200", "kind": "typed"}]


@built
def test_a_row_of_totals_is_put_back_across():
    cells = {f"{c}9": f"=SUM({c}2:{c}8)" for c in "BCDEF"}
    cells["D9"] = 77
    assert offered(workbook(cells)) == {"D9": "SUM(D2:D8)"}


@built
@pytest.mark.parametrize("formula, typed_row, expected", [
    ("=$B$1*A{r}", 4, "$B$1*A4"),                       # a fixed reference stays
    ("=A{r}*$B{r}", 4, "A4*$B4"),                       # half fixed
    ('=IF(A{r}>5,"big, A1","small")', 4, 'IF(A4>5,"big, A1","small")'),   # text is left alone
    ("=LOG10(A{r})+1.5E3", 4, "LOG10(A4)+1.5E3"),       # a function that looks like a cell
    ("=Sheet2!A{r}+A{r}", 4, "Sheet2!A4+A4"),           # another sheet moves too
    ("=SUM(A:A)+A{r}", 4, "SUM(A:A)+A4"),               # a whole column does not move
])
def test_the_formula_is_moved_like_a_copy_down(formula, typed_row, expected):
    cells = column(formula, typed={f"C{typed_row}": 5})
    found = offered(workbook(cells, more={"Sheet2": {"A1": 1}}))
    assert found == {f"C{typed_row}": expected}


@built
@pytest.mark.parametrize("cells", [
    {**column(), "C4": 7, "C5": "=A5+B5"},               # the neighbours disagree
])
def test_nothing_is_offered_when_it_is_not_certain(cells):
    assert offered(workbook(cells)) == {}


@built
def test_a_table_reference_is_by_name_so_it_does_not_move():
    cells = column("=SUM(A{r}:A{r})", typed={"C4": 1})
    cells["C3"], cells["C5"] = "=Table1[@A]", "=Table1[@A]"
    assert offered(workbook(cells)) == {"C4": "Table1[@A]"}


@built
def test_a_reference_to_another_workbook_stops_the_offer():
    cells = column("=SUM(A{r}:A{r})", typed={"C4": 1})
    cells["C3"], cells["C5"] = "=[1]Sheet1!A3", "=[1]Sheet1!A5"
    assert offered(workbook(cells)) == {}


@built
def test_text_over_a_formula_is_offered_too():
    assert offered(workbook(column(typed={"C4": "none"}))) == {"C4": "A4*B4"}


@built
def test_a_formula_that_would_leave_the_sheet_is_not_offered():
    cells = {"C2": "=A1048576", "C3": "=A1048576", "C4": 5, "C5": "=A1048576", "C6": "=A1048576"}
    report = runner.propose(workbook(cells))
    sheet = report["sheets"][0]
    assert sheet["proposals"] == [] and sheet["skipped"] == [{"cell": "C4", "why": "not_supported"}]


@built
def test_the_new_file_has_the_formula_and_changes_nothing_else():
    data = workbook(column(typed={"C4": 1200}))
    new, changed = runner.apply(data, [(SHEET1, "C4")])
    assert changed == 1
    sheet = openpyxl.load_workbook(io.BytesIO(new)).active
    assert [sheet[f"C{r}"].value for r in range(2, 8)] == [f"=A{r}*B{r}" for r in range(2, 8)]
    old, now = zipfile.ZipFile(io.BytesIO(data)), zipfile.ZipFile(io.BytesIO(new))
    assert now.testzip() is None and old.namelist() == now.namelist()
    assert [n for n in old.namelist() if n != SHEET1 and old.read(n) != now.read(n)] == []
    assert not [f for f in runner.check(new, "fixed.xlsx")["findings"] if f["severity"] == "bad"]


@built
def test_only_the_chosen_cells_change():
    cells = column(typed={"C4": 1200})
    cells.update({f"D{r}": f"=C{r}+1" for r in range(2, 8)})
    cells["D5"] = 9
    data = workbook(cells)
    new, _ = runner.apply(data, [(SHEET1, "D5")])
    sheet = openpyxl.load_workbook(io.BytesIO(new)).active
    assert sheet["D5"].value == "=C5+1" and sheet["C4"].value == 1200


@built
def test_a_cell_that_is_no_longer_offered_refuses_the_whole_request():
    data = workbook(column(typed={"C4": 1200}))
    with pytest.raises(runner.CheckError) as raised:
        runner.apply(data, [(SHEET1, "C4"), (SHEET1, "C6")])        # C6 is a formula already
    assert raised.value.code == "stale"


@built
def test_the_caller_cannot_say_what_to_write():
    data = workbook(column(typed={"C4": 1200}))
    for part, cell in [("../x.xml", "C4"), (SHEET1, "C4;calc"), (SHEET1, "")]:
        with pytest.raises(runner.CheckError):
            runner.apply(data, [(part, cell)])
    with pytest.raises(runner.CheckError):
        runner.apply(data, [])


@built
def test_shared_formulas_are_followed():
    """Excel writes a column filled down as one shared formula; the others only point at it."""
    data = workbook(column(typed={"C4": 1200}))
    old = zipfile.ZipFile(io.BytesIO(data))
    text = old.read(SHEET1).decode("utf-8")
    for r in (2, 3, 5, 6, 7):
        text = re.sub(rf'(<c r="C{r}"[^>]*>)<f>[^<]*</f>',
                      r'\1<f t="shared" ref="C2:C7" si="0">A2*B2</f>' if r == 2 else r'\1<f t="shared" si="0"/>', text)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name in old.namelist():
            z.writestr(name, text if name == SHEET1 else old.read(name))
    assert offered(out.getvalue()) == {"C4": "A4*B4"}


@built
def test_workbooks_are_asked_to_recalculate_when_opened():
    data = workbook(column(typed={"C4": 1200}))
    old = zipfile.ZipFile(io.BytesIO(data))
    assert b"<calcPr" in old.read("xl/workbook.xml")
    new, _ = runner.apply(data, [(SHEET1, "C4")])
    assert b'fullCalcOnLoad="1"' in zipfile.ZipFile(io.BytesIO(new)).read("xl/workbook.xml")


@built
@pytest.mark.parametrize("junk", [b"", b"hello", b"PK\x05\x06" + b"\0" * 18, b"%PDF-1.7\n%%EOF"])
def test_a_file_that_is_not_a_workbook_gives_no_offer_and_no_crash(junk):
    report = runner.propose(junk)
    assert report["proposed"] == 0
    with pytest.raises(runner.CheckError):
        runner.apply(junk, [(SHEET1, "C4")])


@built
def test_a_workbook_with_no_typed_over_cells_offers_nothing():
    assert runner.propose(workbook(column()))["proposed"] == 0


@built
def test_damaged_sheets_never_crash_the_checker():
    """A sheet cut, doubled or sprinkled with markup characters is refused or ignored, never a crash."""
    import random
    base = workbook(column(typed={"C4": 1200}))
    old = zipfile.ZipFile(io.BytesIO(base))
    xml = old.read(SHEET1).decode("utf-8")
    pieces = list('<>/"\'&;=$:![]()#@ ก{}') + ["<c ", "</c>", "<f>", "</f>", "<v>", 'r="C4"', 't="s"']
    rng = random.Random(7)
    for _ in range(120):
        text = xml
        for _ in range(rng.randint(1, 6)):
            at = rng.randrange(len(text))
            kind = rng.random()
            if kind < 0.4:
                text = text[:at] + rng.choice(pieces) + text[at:]
            elif kind < 0.7:
                text = text[:at] + text[at + rng.randint(1, 12):]
            elif kind < 0.85:
                text = text[:at]
            else:
                text = text[:at] + text[rng.randrange(len(text)):rng.randrange(len(text))] + text[at:]
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for name in old.namelist():
                z.writestr(name, text if name == SHEET1 else old.read(name))
        data = out.getvalue()
        runner.propose(data)                                   # always answers
        try:
            runner.apply(data, [(SHEET1, "C4")])
        except runner.CheckError as exc:
            assert exc.code in {"stale", "not_readable", "nothing_chosen", "self_check"}, exc.code


def kinds(data: bytes) -> dict:
    return {p["cell"]: p["kind"] for s in runner.propose(data)["sheets"] for p in s["proposals"]}


@built
def test_several_values_in_a_row_are_all_offered():
    cells = column(rows=range(2, 12), typed={"C5": 1, "C6": 2, "C7": 3, "C8": 4})
    data = workbook(cells)
    assert offered(data) == {f"C{r}": f"A{r}*B{r}" for r in (5, 6, 7, 8)}
    assert set(kinds(data).values()) == {"typed"}


@built
def test_a_cleared_cell_between_formulas_is_offered_as_empty():
    cells = column(rows=range(2, 12))
    cells["C6"] = None
    data = workbook(cells)
    assert offered(data) == {"C6": "A6*B6"} and kinds(data) == {"C6": "empty"}
    new, _ = runner.apply(data, [(SHEET1, "C6")])
    assert openpyxl.load_workbook(io.BytesIO(new)).active["C6"].value == "=A6*B6"


@built
def test_a_whole_blank_row_is_a_separator_not_a_lost_formula():
    cells = column(rows=range(2, 12))
    for ref in ("A6", "B6", "C6"):
        cells[ref] = None                                     # nothing at all on row 6
    assert offered(workbook(cells)) == {}


@built
def test_a_cleared_cell_at_the_end_of_its_row_is_put_in_its_place():
    cells = column(rows=range(2, 12))
    cells["C6"] = None
    new, _ = runner.apply(workbook(cells), [(SHEET1, "C6")])
    sheet = openpyxl.load_workbook(io.BytesIO(new)).active
    assert sheet["C6"].value == "=A6*B6" and sheet["C5"].value == "=A5*B5" and sheet["C7"].value == "=A7*B7"
    assert not [f for f in runner.check(new, "x.xlsx")["findings"] if f["severity"] == "bad"]


@built
def test_blank_space_outside_the_run_is_left_alone():
    cells = column(rows=range(2, 8))
    cells["C12"] = "=A12*B12"                                  # far away: not a gap to fill
    assert offered(workbook(cells)) == {}


@built
def test_a_number_beside_a_run_of_formulas_is_offered_on_one_side_only():
    cells = column(rows=range(2, 8))
    cells["C7"] = 55
    data = workbook(cells)
    assert offered(data) == {"C7": "A7*B7"} and kinds(data) == {"C7": "edge"}


@built
def test_a_header_over_a_run_of_formulas_is_not_a_lost_formula():
    cells = column(rows=range(2, 8))
    cells["C1"] = "Total"
    assert offered(workbook(cells)) == {}


@built
def test_a_total_typed_under_a_filled_column_is_offered_as_a_guess_only():
    """The wrong answer is possible here, which is why the page does not tick it."""
    cells = column(rows=range(2, 8))
    cells["C8"] = 999
    cells["C9"] = "=SUM(C2:C7)"
    data = workbook(cells)
    assert kinds(data) == {"C8": "edge"}


@built
def test_merged_cells_are_not_filled():
    cells = {f"C{r}": f"=A{r}" for r in (1, 2, 3, 6, 7, 8)}
    for r in (1, 2, 3, 6, 7, 8):
        cells[f"A{r}"] = r
    wb = openpyxl.Workbook()
    ws = wb.active
    for ref, value in cells.items():
        ws[ref] = value
    ws.merge_cells("C4:C5")
    out = io.BytesIO()
    wb.save(out)
    assert offered(out.getvalue()) == {}
