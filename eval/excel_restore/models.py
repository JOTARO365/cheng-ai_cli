"""Three workbooks of rising complexity, written with openpyxl.

Excel itself finishes them (see worker.ps1): it fills the formula columns so they are saved
as shared formulas the way a person's fill-down would be, works every value out, and writes
the files that the tests damage.  Each builder returns a manifest for that step:

    fills    [{sheet, range, formula}]   one formula assigned to a whole range (shared formulas)
    arrays   [{sheet, cell, formula}]    array (Ctrl+Shift+Enter) formulas
    tables   [{sheet, range, name, column, formula}]  a table with a calculated column
    names    [{name, refers}]            defined names

Constants that are inputs on purpose (a tax rate, a threshold) sit among the formulas: the
checker may point at them, and that is counted as "flagged though meant".
"""
from __future__ import annotations

import random
from datetime import date, timedelta
from pathlib import Path

import openpyxl
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

ITEMS = ["ปากกา", "สมุด", "กระดาษ A4", "แฟ้ม", "คลิปหนีบ", "เทปใส", "ซองจดหมาย", "แท่นปั๊ม", "กรรไกร", "ลวดเย็บ"]


def _bold(ws, row=1):
    for cell in ws[row]:
        if cell.value is not None:
            cell.font = Font(bold=True)


def low(path: Path) -> dict:
    """One sheet: an order form.  Formulas down a column, totals, a tax and a discount input."""
    rng = random.Random(1)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "ใบสั่งซื้อ"
    ws.append(["รายการ", "จำนวน", "ราคาต่อหน่วย", "รวม", "สะสม", None, "ค่าตั้ง", "ค่า"])
    for r, item in enumerate(ITEMS, start=2):
        ws.append([item, rng.randint(2, 40), rng.choice([15, 25, 45, 80, 120, 250]), None, None])
    ws["G2"], ws["H2"] = "อัตราส่วนลด", 0.05          # inputs on purpose
    ws["G3"], ws["H3"] = "อัตรา VAT", 0.07
    ws["A12"], ws["D12"] = "รวมก่อนลด", "=SUM(D2:D11)"
    ws["A13"], ws["D13"] = "ส่วนลด", "=D12*$H$2"
    ws["A14"], ws["D14"] = "VAT", "=(D12-D13)*$H$3"
    ws["A15"], ws["D15"] = "สุทธิ", "=D12-D13+D14"
    _bold(ws)
    wb.save(path)
    return {"fills": [{"sheet": "ใบสั่งซื้อ", "range": "D2:D11", "formula": "=B2*C2"},
                      {"sheet": "ใบสั่งซื้อ", "range": "E2:E11", "formula": "=SUM($D$2:D2)"}],
            "arrays": [], "tables": [], "names": []}


def medium(path: Path) -> dict:
    """Three sheets: monthly sales with cross-sheet prices, tiers, running totals, a lookup page."""
    rng = random.Random(2)
    wb = openpyxl.Workbook()
    data = wb.active
    data.title = "ข้อมูล"
    cfg = wb.create_sheet("ตั้งค่า")
    summary = wb.create_sheet("สรุป")

    cfg.append(["สินค้า", "ราคา"])
    for n, price in enumerate([120, 85, 240, 60, 310], start=1):
        cfg.append([f"P{n}", price])
    cfg["A8"], cfg["B8"] = "เกณฑ์ส่วนลด", 50000          # inputs on purpose
    cfg["A9"], cfg["B9"] = "อัตราส่วนลด", 0.03

    data.append(["เดือน", "P1", "P2", "P3", "P4", "P5", "รายได้", "ส่วนลด", "สุทธิ", "สะสม", "เติบโต", "สัดส่วน", "สถานะ"])
    months = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]
    for month in months:
        data.append([month] + [rng.randint(20, 160) for _ in range(5)])
    data["K2"] = "-"                                       # the first month has nothing to grow from
    data["A14"] = "รวม"
    for col in "GHIJ":
        data[f"{col}14"] = f"=SUM({col}2:{col}13)"
    data["K14"] = "=AVERAGE(K3:K13)"
    _bold(data)

    summary["A1"] = "สรุปปี"
    summary["A2"], summary["B2"] = "รายได้สุทธิรวม", "=SUM(ข้อมูล!I2:I13)"
    summary["A3"], summary["B3"] = "เดือนที่สูงสุด (ยอด)", "=MAX(ข้อมูล!I2:I13)"
    summary["A4"], summary["B4"] = "เดือนที่สูงสุด", "=INDEX(ข้อมูล!A2:A13,MATCH(B3,ข้อมูล!I2:I13,0))"
    summary["A5"], summary["B5"] = "ราคา P3", '=VLOOKUP("P3",ตั้งค่า!A2:B6,2,FALSE)'
    summary["A6"], summary["B6"] = "ข้อความ", '="รวม "&TEXT(B2,"#,##0")&" บาท"'
    summary["A7"], summary["B7"] = "ส่วนลดรวม", '=SUMIF(ข้อมูล!H2:H13,">0")'
    summary["A8"], summary["B8"] = "เดือนที่ได้ส่วนลด", '=COUNTIF(ข้อมูล!H2:H13,">0")'
    wb.save(path)

    prices = ["ตั้งค่า!$B$2", "ตั้งค่า!$B$3", "ตั้งค่า!$B$4", "ตั้งค่า!$B$5", "ตั้งค่า!$B$6"]
    revenue = "=" + "+".join(f"{c}2*{p}" for c, p in zip("BCDEF", prices))
    return {"fills": [
        {"sheet": "ข้อมูล", "range": "G2:G13", "formula": revenue},
        {"sheet": "ข้อมูล", "range": "H2:H13", "formula": "=IF(G2>=ตั้งค่า!$B$8,G2*ตั้งค่า!$B$9,0)"},
        {"sheet": "ข้อมูล", "range": "I2:I13", "formula": "=G2-H2"},
        {"sheet": "ข้อมูล", "range": "J2:J13", "formula": "=SUM($I$2:I2)"},
        {"sheet": "ข้อมูล", "range": "K3:K13", "formula": "=I3/I2-1"},
        {"sheet": "ข้อมูล", "range": "L2:L13", "formula": "=I2/SUM($I$2:$I$13)"},
        {"sheet": "ข้อมูล", "range": "M2:M13", "formula": '=IF(I2>AVERAGE($I$2:$I$13),"สูง","ต่ำ")'}],
        "arrays": [], "tables": [], "names": []}


def high(path: Path) -> dict:
    """Six sheets and some three thousand formulas: lookups, nested IFs, SUMIFS, a table with
    structured references, an array formula, a defined name, whole-column references."""
    rng = random.Random(3)
    wb = openpyxl.Workbook()
    orders = wb.active
    orders.title = "คำสั่งซื้อ"
    products = wb.create_sheet("สินค้า")
    cfg = wb.create_sheet("ตั้งค่า")
    monthly = wb.create_sheet("สรุปรายเดือน")
    table = wb.create_sheet("ตาราง")
    dash = wb.create_sheet("แดชบอร์ด")
    helper = wb.create_sheet("ช่วย")
    helper.sheet_state = "hidden"

    cfg["A1"], cfg["B1"] = "VAT", 0.07                    # inputs on purpose
    cfg["A2"], cfg["B2"] = "เกณฑ์ VIP", 20000
    cfg["A3"], cfg["B3"] = "เกณฑ์จำนวน VIP", 10

    products.append(["รหัส", "ราคา", "ต้นทุน", "หมวด", "กำไรต่อหน่วย", "อัตรากำไร"])
    cats = ["เครื่องเขียน", "กระดาษ", "อุปกรณ์สำนักงาน", "อื่นๆ"]
    for n in range(1, 21):
        price = rng.choice([45, 90, 150, 320, 780, 1500])
        products.append([f"SKU{n:02d}", price, round(price * rng.uniform(0.5, 0.8), 2), rng.choice(cats)])
    for r in range(2, 22):
        products[f"E{r}"] = f"=B{r}-C{r}"
        products[f"F{r}"] = f"=E{r}/B{r}"

    orders.append(["เลขที่", "วันที่", "สินค้า", "จำนวน", "ราคา", "ก่อนลด", "ส่วนลด", "หลังลด", "ภาษี", "รวมสุทธิ", "เดือน", "หมวด", "สถานะ"])
    start = date(2026, 1, 1)
    for n in range(1, 301):
        orders.append([f"SO{n:04d}", start + timedelta(days=rng.randint(0, 364)), f"SKU{rng.randint(1, 20):02d}",
                       rng.randint(1, 60)])
    dv = DataValidation(type="whole", operator="between", formula1="1", formula2="1000")
    orders.add_data_validation(dv)
    dv.add("D2:D301")
    orders.conditional_formatting.add("J2:J301", CellIsRule(operator="greaterThan", formula=["50000"],
                                                            fill=PatternFill("solid", fgColor="FFC7CE")))
    orders.merge_cells("O1:P1")
    orders["O1"] = "หมายเหตุ"
    _bold(orders)

    monthly.append(["เดือน", "ยอดรวม", "จำนวนรายการ", "เฉลี่ยต่อรายการ", "สัดส่วน", "สะสม"])
    for m in range(1, 13):
        monthly.append([f"2026-{m:02d}"])
    monthly["A14"] = "รวม"
    for col in "BC":
        monthly[f"{col}14"] = f"=SUM({col}2:{col}13)"
    monthly["B16"], monthly["B17"] = "=SUM(คำสั่งซื้อ!J:J)", "=B16-B14"        # a whole column; a check

    table.append(["รายการ", "จำนวน", "ราคา"])
    for n in range(1, 11):
        table.append([f"T{n}", rng.randint(1, 30), rng.choice([10, 25, 40, 75])])

    dash["A1"] = "แดชบอร์ด"
    labels = ["ยอดรวม", "ค่าเฉลี่ย", "รายการ VIP", "เดือนยอดสูงสุด", "รายการสูงสุด", "กำไรเฉลี่ย", "ยอดตาราง", "ส่วนต่าง"]
    forms = ["=สรุปรายเดือน!B14", "=AVERAGE(คำสั่งซื้อ!J2:J301)", '=COUNTIF(คำสั่งซื้อ!M2:M301,"VIP")',
             "=INDEX(สรุปรายเดือน!A2:A13,MATCH(MAX(สรุปรายเดือน!B2:B13),สรุปรายเดือน!B2:B13,0))",
             "=MAX(คำสั่งซื้อ!J2:J301)", "=AVERAGE(สินค้า!F2:F21)", "=SUM(ตาราง!D2:D11)", "=B2-B8"]
    for r, (label, formula) in enumerate(zip(labels, forms), start=2):
        dash[f"A{r}"], dash[f"B{r}"] = label, formula
    helper["A1"], helper["B1"] = "ผลรวมช่วย", "=SUM(สินค้า!B2:B21)"
    wb.save(path)

    O = "คำสั่งซื้อ"
    return {"fills": [
        {"sheet": O, "range": "E2:E301", "formula": "=VLOOKUP(C2,สินค้า!$A$2:$C$21,2,FALSE)"},
        {"sheet": O, "range": "F2:F301", "formula": "=D2*E2"},
        {"sheet": O, "range": "G2:G301", "formula": "=IF(F2>=10000,0.1,IF(F2>=5000,0.05,IF(F2>=2000,0.02,0)))"},
        {"sheet": O, "range": "H2:H301", "formula": "=F2*(1-G2)"},
        {"sheet": O, "range": "I2:I301", "formula": "=ROUND(H2*ตั้งค่า!$B$1,2)"},
        {"sheet": O, "range": "J2:J301", "formula": "=H2+I2"},
        {"sheet": O, "range": "K2:K301", "formula": '=TEXT(B2,"yyyy-mm")'},
        {"sheet": O, "range": "L2:L301", "formula": "=INDEX(สินค้า!$D$2:$D$21,MATCH(C2,สินค้า!$A$2:$A$21,0))"},
        {"sheet": O, "range": "M2:M301", "formula": '=IF(AND(D2>ตั้งค่า!$B$3,J2>ตั้งค่า!$B$2),"VIP","")'},
        {"sheet": "สรุปรายเดือน", "range": "B2:B13", "formula": "=SUMIFS(คำสั่งซื้อ!$J$2:$J$301,คำสั่งซื้อ!$K$2:$K$301,$A2)"},
        {"sheet": "สรุปรายเดือน", "range": "C2:C13", "formula": "=COUNTIFS(คำสั่งซื้อ!$K$2:$K$301,$A2)"},
        {"sheet": "สรุปรายเดือน", "range": "D2:D13", "formula": "=IF(C2=0,0,B2/C2)"},
        {"sheet": "สรุปรายเดือน", "range": "E2:E13", "formula": "=B2/$B$14"},
        {"sheet": "สรุปรายเดือน", "range": "F2:F13", "formula": "=SUM($B$2:B2)"}],
        "arrays": [{"sheet": "สรุปรายเดือน", "cell": "B18", "formula": "=SUM(IF(คำสั่งซื้อ!D2:D301>10,1,0))"}],
        "tables": [{"sheet": "ตาราง", "range": "A1:D11", "name": "Lines", "column": 4, "header": "รวม",
                    "formula": "=[@จำนวน]*[@ราคา]"}],
        "names": [{"name": "อัตราภาษี", "refers": "=ตั้งค่า!$B$1"}]}


MODELS = {"low": low, "medium": medium, "high": high}
