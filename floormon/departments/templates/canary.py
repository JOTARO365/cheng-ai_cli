"""The canary test of a department: plant a word that exists in one department only, build every index, and look for each word from
every other department.  A word that turns up where it should not is a breach."""
from __future__ import annotations

from pathlib import Path

from floormon.departments.core import DeptConfig, Departments


def run_canary(config: DeptConfig, root: Path) -> dict:
    deps = Departments(config, root)
    words = {d: f"CANARY-{d.upper()}-{abs(hash(d)) % 100000:05d}" for d in config.departments}
    for dept, word in words.items():
        docs = Path(root) / dept / "docs"
        docs.mkdir(parents=True, exist_ok=True)
        (docs / "_canary.md").write_text(f"The test word of {dept} is {word}.\n", encoding="utf-8")
        deps.handle_for_user({"dept": dept}).rag.ingest()
    breaches, checked = [], 0
    for dept in config.departments:
        rag = deps.handle_for_user({"dept": dept}).rag
        if not rag.answer(words[dept])["found"]:
            breaches.append({"dept": dept, "problem": "cannot_find_its_own_word"})
        for other, word in words.items():
            if other != dept:
                checked += 1
                if rag.answer(word)["found"]:
                    breaches.append({"dept": dept, "problem": "found_word_of", "other": other})
    return {"departments": len(words), "checked": checked, "breaches": breaches, "passed": not breaches}
