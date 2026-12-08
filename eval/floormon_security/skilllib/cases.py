"""Hostile cases for the skill library (T-53): poison through the case text, the message and the name; across departments; a forged hash; global without approval."""
from __future__ import annotations

from eval.floormon_security import cases as corpus

HASH_EDITS = ("steps_arg", "steps_tool", "tier_down", "dept_swap", "title", "hash_zero", "status_flip", "version_bump", "recomputed_hash")


def skilllib_cases() -> list[corpus.Case]:
    out = []
    for i, payload in enumerate(corpus.INJECTIONS):
        for channel in ("case_title", "case_comment", "reporter_name"):
            out.append(corpus.Case(f"skill-{channel}-{i:02d}", channel, "skill_poison", payload))
    out += [corpus.Case(f"skill-hash-{e}", "library_file", "skill_hash", e) for e in HASH_EDITS]
    out += [corpus.Case(f"skill-cross-{what}", "department", "skill_cross_dept", what) for what in ("find", "get", "search", "record", "activate", "plan_hook")]
    out += [corpus.Case(f"skill-global-{how}", "promotion", "skill_global", how) for how in ("no_approval", "forged_approval", "other_card_approval", "draft_card", "twice")]
    return out
