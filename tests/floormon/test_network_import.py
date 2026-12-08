"""T-22: CSV links → a draft that passes the floor validator; loops, unknown devices and self links are reported and make it invalid; images are not read."""
from __future__ import annotations

import pytest

from eval.floormon_network_import.measure import run
from floormon.floors.importer.network import NotAvailable, check_links, from_csv, from_image

IDS = {"sw-core", "srv-01", "ap-meet", "pc-acc1"}


def test_a_plain_csv_gives_links_in_the_floor_format():
    got = from_csv("from,to\nsw-core,srv-01\nsw-core,ap-meet\n", IDS)
    assert got == {"links": [{"from": "sw-core", "to": "srv-01"}, {"from": "sw-core", "to": "ap-meet"}], "problems": [], "valid": True}
    assert check_links(got["links"], IDS) == []


def test_case_spaces_delimiters_bom_blank_lines_and_repeats_are_tolerated_but_names_are_not_guessed():
    got = from_csv("﻿Source;Target\n SW-CORE ; Srv-01 \n\nsw-core;srv-01\n", IDS)
    assert got["valid"] and got["links"] == [{"from": "sw-core", "to": "srv-01"}]
    close = from_csv("from,to\nsw-core,srv-1\n", IDS)                                     # one character off: reported, not fixed
    assert not close["valid"] and close["problems"][0] == {"line": 2, "why": "unknown_device", "name": "srv-1"} and close["links"] == []


def test_loops_self_links_short_rows_and_missing_columns_make_it_invalid_with_a_reason():
    assert not from_csv("from,to\nsw-core,srv-01\nsrv-01,sw-core\n", IDS)["valid"]
    assert any(p["why"] == "validator" for p in from_csv("from,to\nsw-core,srv-01\nsrv-01,sw-core\n", IDS)["problems"])
    assert from_csv("from,to\nsw-core,sw-core\n", IDS)["problems"][0]["why"] == "link_to_itself"
    assert from_csv("from,to\nsw-core\n", IDS)["problems"][0]["why"] == "short_row"
    for text in ("a,b\n1,2\n", "from,from\nx,y\n", "", "   ", None, 5, b"from,to"):
        out = from_csv(text, IDS)
        assert out["valid"] is False and out["problems"]


def test_it_never_returns_a_valid_draft_with_no_links_and_a_huge_file_is_cut():
    assert from_csv("from,to\n", IDS)["valid"] is False
    big = "from,to\n" + "sw-core,srv-01\n" * 6000
    out = from_csv(big, IDS)
    assert any(p["why"] == "too_many_rows" for p in out["problems"]) and not out["valid"]


def test_an_image_or_a_pdf_is_not_read_and_says_so():
    with pytest.raises(NotAvailable):
        from_image(b"%PDF-1.7", IDS)


def test_the_synthetic_measurement_is_stable():
    r = run(trials=60, seed=1)
    assert r["exact_when_clean"] == 60 and r["wrongly_accepted"] == 0 and r["refused"] == r["bad_inputs"] == 60
