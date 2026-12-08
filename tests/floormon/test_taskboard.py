"""T-116: the counts match a sample file exactly, and the real file is readable."""
from __future__ import annotations

from pathlib import Path

from floormon.taskboard import read, summary

SAMPLE = """# x
- [x] **T-1** · done one
  - ตรวจโดย task-checker 2026-12-08: PASS — ok
- [x] **T-2** · done, never checked
- [ ] **T-3** · open and worked
  - **สถานะ 2026-12-08:** half
  - **ตรวจโดย task-checker 2026-12-08: PARTIAL** — gaps
- [ ] **T-4** · open untouched, needs หน้าจอ
- [ ] **T-5b** · เจ้าของต้องตัดสิน
  - **ตรวจโดย task-checker 2026-12-08: PASS** — ok
"""


def test_the_counts_match_a_sample_exactly(tmp_path):
    f = tmp_path / "t.md"
    f.write_text(SAMPLE, encoding="utf-8")
    rows = read(f)
    assert [r["id"] for r in rows] == ["T-1", "T-2", "T-3", "T-4", "T-5b"]
    assert summary(rows) == {"total": 5, "closed": 2, "open": 3, "open_worked": 1, "open_untouched": 2, "open_checked_pass": 1, "open_checked_not_pass": 1,
                             "open_mentions_owner": 1, "closed_without_check": ["T-2"], "open_mentions_owner_ids": ["T-5b"], "duplicate_ids": [], "scope": summary(rows)["scope"]}
    assert next(r for r in rows if r["id"] == "T-4")["ui"] is True


def test_the_real_file_is_read_and_ids_are_unique():
    rows = read(Path(__file__).resolve().parents[2] / "docs" / "TASKS.md")
    ids = [r["id"] for r in rows]
    assert len(rows) > 90 and len(ids) == len(set(ids))


def test_fenced_examples_duplicates_and_capital_x_are_handled_and_a_claim_in_prose_is_not_a_verdict(tmp_path):     # found by task-checker
    f = tmp_path / "t.md"
    f.write_text("```\n- [x] **T-9** · only an example\n```\n- [X] **T-1** · done\n- [ ] **T-1** · again\n- [ ] **T-2** · open\n  note: ตรวจโดย task-checker 2026-12-08: PASS (written by the builder in prose)\n", encoding="utf-8")
    rows = read(f)
    assert [r["id"] for r in rows] == ["T-1", "T-1", "T-2"] and rows[0]["closed"] and rows[2]["checked"] == ""
    assert summary(rows)["duplicate_ids"] == ["T-1"]
