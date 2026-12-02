"""
tests/floormon/test_rescue.py
-----------------------------
Making a new zip-based file from the parts of a damaged one that still read: the
table of contents and checksums are made again, lost parts are named, nothing is
invented.  Runs the real checker program; skipped until it is built
(``cargo build --release`` in native/filecheck).

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_rescue.py -q
"""
from __future__ import annotations

import io
import struct
import zipfile

import openpyxl
import pytest

from floormon.sandbox import runner

built = pytest.mark.skipif(runner.program() is None, reason="filecheck is not built")


def workbook() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "งบ"
    for r in range(2, 12):
        ws[f"A{r}"], ws[f"B{r}"], ws[f"C{r}"] = r, 10, f"=A{r}*B{r}"
    wb.create_sheet("สรุป")["A1"] = "รวม"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def values(data: bytes) -> dict:
    wb = openpyxl.load_workbook(io.BytesIO(data))
    return {(s.title, c.coordinate): c.value for s in wb for row in s.iter_rows() for c in row if c.value is not None}


def central_entries(data: bytes) -> list[int]:
    out, at = [], data.find(b"PK\x01\x02")
    while at != -1:
        out.append(at)
        at = data.find(b"PK\x01\x02", at + 4)
    return out


@built
def test_a_file_whose_table_of_contents_is_gone_is_made_whole_again():
    data = workbook()
    new, report = runner.rescue(data[:-30])
    assert values(new) == values(data)
    assert report["directory_was_whole"] is False and report["lost_count"] == 0
    assert not [f for f in runner.check(new, "a.xlsx")["findings"] if f["severity"] == "bad"]


@built
def test_a_wrong_stored_checksum_is_written_again_and_said():
    data = bytearray(workbook())
    central = central_entries(bytes(data))[0]
    local = struct.unpack_from("<I", data, central + 42)[0]
    for at in (central + 16, local + 14):
        data[at] ^= 0xFF
    assert zipfile.ZipFile(io.BytesIO(bytes(data))).testzip() is not None   # the damage is real
    new, report = runner.rescue(bytes(data))
    assert report["resummed_count"] == 1 and len(report["resummed"]) == 1
    assert values(new) == values(workbook())
    assert zipfile.ZipFile(io.BytesIO(new)).testzip() is None


@built
def test_a_part_that_cannot_be_unpacked_is_left_out_and_named():
    data = bytearray(workbook())
    zf = zipfile.ZipFile(io.BytesIO(bytes(data)))
    info = zf.getinfo("xl/worksheets/sheet2.xml")
    start = info.header_offset + 30 + len(info.filename.encode()) + 0
    data[start + 2] ^= 0xFF                       # inside the packed bytes of sheet 2
    new, report = runner.rescue(bytes(data))
    assert report["lost"] == ["xl/worksheets/sheet2.xml"] and report["kept"] >= 5
    names = zipfile.ZipFile(io.BytesIO(new)).namelist()
    assert "xl/worksheets/sheet2.xml" not in names and "xl/worksheets/sheet1.xml" in names


@built
def test_a_file_cut_in_half_keeps_the_parts_that_were_whole():
    data = workbook()
    new, report = runner.rescue(data[: len(data) // 2])
    names = zipfile.ZipFile(io.BytesIO(new)).namelist()
    assert report["kept"] == len(names) >= 1 and report["directory_was_whole"] is False
    assert zipfile.ZipFile(io.BytesIO(new)).testzip() is None


@built
def test_a_healthy_file_is_not_rewritten():
    with pytest.raises(runner.CheckError) as err:
        runner.rescue(workbook())
    assert str(err.value) == "nothing_wrong" or err.value.args[0] == "nothing_wrong"


@built
@pytest.mark.parametrize("data", [b"", b"\0" * 5000, "ไม่ใช่ไฟล์\n".encode() * 80, b"PK\x03\x04" + b"\xff" * 50])
def test_something_that_is_not_an_archive_gives_nothing(data):
    with pytest.raises(runner.CheckError):
        runner.rescue(data)


@built
def test_random_damage_never_crashes_the_rescue():
    import random
    rng = random.Random(7)
    base = workbook()
    for _ in range(300):
        data = bytearray(base)
        for _ in range(rng.randint(1, 20)):
            data[rng.randrange(len(data))] = rng.randrange(256)
        if rng.random() < 0.4:
            data = data[: rng.randrange(1, len(data))]
        try:
            new, report = runner.rescue(bytes(data))
        except runner.CheckError:
            continue
        assert zipfile.ZipFile(io.BytesIO(new)).testzip() is None
        assert report["kept"] == len(zipfile.ZipFile(io.BytesIO(new)).namelist())
