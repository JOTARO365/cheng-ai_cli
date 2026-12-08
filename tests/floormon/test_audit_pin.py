"""T-36: a pin outside the database shows that the newest rows were cut off or the table was rewritten; the pin file itself is signed and in series; secrets do not reach audit details."""
from __future__ import annotations

import json

import pytest

from floormon.audit_log import check, pin
from floormon.server.audit import AuditTrail

KEY = b"k" * 32


class Chain:
    """What fm_audit does: rows with ids and a hash that covers the one before."""
    def __init__(self):
        self.rows = []

    def add(self, text):
        import hashlib
        prev = self.rows[-1][1] if self.rows else ""
        self.rows.append((len(self.rows) + 1, hashlib.sha256((prev + text).encode()).hexdigest()))

    def audit_head(self):
        return self.rows[-1] if self.rows else None

    def audit_hash_at(self, row_id):
        return next((h for i, h in self.rows if i == row_id), None)


def filled(n=5):
    c = Chain()
    for i in range(n):
        c.add(f"event {i}")
    return c


def test_a_pin_and_a_check_on_an_untouched_log_are_ok_and_an_unmoved_head_is_not_pinned_twice(tmp_path):
    f = tmp_path / "pins.jsonl"; c = filled()
    assert pin(c, f, KEY)["seq"] == 1 and pin(c, f, KEY) is None
    c.add("more"); assert pin(c, f, KEY)["seq"] == 2
    assert check(c, f, KEY) == {"ok": True, "pins": 2, "problems": []}


def test_cutting_off_the_newest_rows_is_seen_though_the_remaining_chain_is_fine(tmp_path):
    f = tmp_path / "pins.jsonl"; c = filled(8); pin(c, f, KEY)
    c.rows = c.rows[:5]                                   # the tail is deleted; what is left still links up
    assert check(c, f, KEY)["problems"] == [{"seq": 1, "why": "row_missing"}]


def test_a_whole_table_rewritten_with_a_new_consistent_chain_is_seen(tmp_path):
    f = tmp_path / "pins.jsonl"; c = filled(6); pin(c, f, KEY)
    fake = Chain()
    for i in range(6):
        fake.add(f"a different story {i}")
    assert check(fake, f, KEY)["problems"] == [{"seq": 1, "why": "row_changed"}]


def test_the_pin_file_cannot_be_edited_reordered_or_have_a_hole_without_notice(tmp_path):
    f = tmp_path / "pins.jsonl"; c = filled()
    for _ in range(3):
        pin(c, f, KEY); c.add("x")
    lines = f.read_text().splitlines()
    edited = [lines[0], json.dumps({**json.loads(lines[1]), "row_hash": "0" * 64}), lines[2]]
    f.write_text("\n".join(edited) + "\n"); assert "pin_file_edited" in {p["why"] for p in check(c, f, KEY)["problems"]}
    f.write_text("\n".join([lines[0], lines[2]]) + "\n"); assert "pin_missing_in_series" in {p["why"] for p in check(c, f, KEY)["problems"]}
    f.write_text("\n".join(lines) + "\nnot json\n"); assert not check(c, f, KEY)["ok"]
    assert not check(c, f, b"another key of enough length")["ok"]                     # nobody without the key can make a valid line


def test_a_deleted_tail_of_the_pin_file_is_a_known_limit_and_a_short_key_is_refused(tmp_path):
    f = tmp_path / "pins.jsonl"; c = filled()
    pin(c, f, KEY); c.add("x"); pin(c, f, KEY)
    f.write_text(f.read_text().splitlines()[0] + "\n")
    assert check(c, f, KEY)["ok"] is True                                              # recorded in the docstring: not noticed
    with pytest.raises(ValueError):
        pin(c, f, b"short")


def test_a_sink_that_fails_does_not_undo_the_pin(tmp_path):
    f = tmp_path / "pins.jsonl"; seen = []
    def bad(rec): raise OSError("mail down")
    assert pin(filled(), f, KEY, sinks=(bad, seen.append))["seq"] == 1 and len(seen) == 1 and f.read_text().strip()


class _Store:
    def __init__(self): self.rows = []
    def write_audit(self, actor, action, row): self.rows.append((actor, action, row))


def test_a_secret_that_reaches_an_audit_detail_by_mistake_is_hidden_before_the_row_is_written():
    store = _Store(); trail = AuditTrail(store)
    canary = "Sup3rSecretValue-9981-real"
    assert trail.record("kim", "login", f"password: {canary}", note=f"token={canary} api_key: {canary}", password=canary)
    text = json.dumps(store.rows)
    assert canary not in text


def test_an_ordinary_field_whose_name_only_contains_pass_is_not_hidden():
    store = _Store(); AuditTrail(store).record("kim", "department_canary", "all", passed=True, bypassed=3, tokens_used=12, new_password="x" * 12)
    row = store.rows[0][2]
    assert row["passed"] is True and row["bypassed"] == 3 and row["tokens_used"] == 12 and row["new_password"] == "[secret]"
