"""Finding past tickets that look like this one (T-110) — no model, no vectors.

Words are first turned into one spelling per meaning (so "ปริ้น", "ปริ้นท์", "เครื่องพิมพ์" and "printer" are the same word), then compared by their three-character
runs, as the knowledge book does.  A past case is used only if it was REVIEWED by a person; it belongs to one department and is seen only by that department
unless a person marked it shared; every result carries the ticket it came from, so a person can open it.  A text with too little in it (all common words) finds nothing
rather than something wrong.  This is a finder, not a judge: a result is "a ticket that looks alike", not "the answer"."""
from __future__ import annotations

import re
import threading

from floormon.kb.book import runs, scrub

SCORE_MIN = 0.35
RUNS_MIN = 4                     # a question with fewer distinct runs than this finds nothing
LIMIT_MAX = 5
CASES_MAX = 20000
SYNONYMS: dict[str, tuple[str, ...]] = {
    "พิมพ์": ("ปริ้นเตอร์", "ปริ้นท์", "ปริ้น", "ปรินท์", "ปริ๊น", "printer", "printing", "print", "เครื่องพิมพ์"),
    "อินเทอร์เน็ต": ("อินเตอร์เน็ต", "เน็ตเวิร์ก", "เน็ต", "internet", "network"),
    "ไวไฟ": ("wi-fi", "wifi", "ไวฟาย", "แวนไฟ"),
    "รหัสผ่าน": ("พาสเวิร์ด", "พาสเวิร์ก", "password", "passwd", "รหัส"),
    "สแกน": ("scanner", "scan", "สแกนเนอร์"),
    "คอมพิวเตอร์": ("คอมพ์", "computer", "laptop", "โน้ตบุ๊ก", "โน้ตบุ๊ค", "notebook", "คอม"),
}
_ALIAS = sorted(((alias, canon) for canon, aliases in SYNONYMS.items() for alias in aliases), key=lambda p: -len(p[0]))


def canon(text: object, extra: dict[str, str] | None = None) -> str:
    """One spelling per meaning.  *extra* = aliases a person approved (alias -> canonical word)."""
    out = " ".join(str(text or "")[:2000].casefold().split())
    pairs = sorted([*_ALIAS, *(extra or {}).items()], key=lambda p: -len(p[0])) if extra else _ALIAS
    for alias, word in pairs:
        out = out.replace(alias, " " + word + " ") if not alias.isascii() else re.sub(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", " " + word + " ", out)
    return out


class SimilarCases:
    def __init__(self, aliases: dict[str, str] | None = None) -> None:
        self.aliases = aliases if aliases is not None else {}                 # shared with AliasBook: what a person approved
        self._cases: list[dict] = []
        self._lock = threading.Lock()

    def add(self, *, ticket_id: int, dept: str, title: str, resolution: str, reviewed: bool, shared: bool = False) -> bool:
        """Only a reviewed case with a department and some text is kept."""
        title, resolution = scrub(title, 200), scrub(resolution, 600, lines=True)
        if reviewed is not True or not isinstance(dept, str) or not dept or type(ticket_id) is not int or not title or not resolution:
            return False
        with self._lock:
            kept = [c for c in self._cases if c["ticket_id"] != ticket_id]                  # the newest note of a ticket wins
            if len(kept) >= CASES_MAX:
                return False
            self._cases = kept
            self._cases.append({"ticket_id": ticket_id, "dept": dept, "title": title, "resolution": resolution, "shared": shared is True,
                                "runs": runs(canon(f"{title} {resolution}", self.aliases))})
        return True

    def find(self, dept: str, title: object, detail: object = "", limit: int = 3) -> list[dict]:
        asked = runs(canon(f"{scrub(title, 200)} {scrub(detail, 600)}", self.aliases))
        if len(asked) < RUNS_MIN:
            return []
        found = []
        with self._lock:
            for c in self._cases:
                if c["dept"] != dept and not c["shared"]:
                    continue
                score = len(asked & c["runs"]) / len(asked)
                if score >= SCORE_MIN:
                    found.append((score, c))
        found.sort(key=lambda p: (-p[0], p[1]["ticket_id"]))
        return [{"ticket_id": c["ticket_id"], "title": c["title"], "resolution": c["resolution"], "score": round(score, 2), "own_department": c["dept"] == dept}
                for score, c in found[:max(1, min(limit, LIMIT_MAX)) if type(limit) is int else 3]]
