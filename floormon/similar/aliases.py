"""Proposing new synonyms (T-111).  A PROPOSAL only: nothing changes until a person approves it, and an approval adds one alias to one canonical word that already exists.

Where a proposal comes from: a question that found nothing, and the case a person says it should have found.  Words of the question that the case does not have, and that
are not already a known alias or a common word, are offered as aliases of the canonical word the case does use.  The proposal is read by a person, who may approve it (the
alias then works for every later search), reject it, or ignore it.  Text in a proposal is data: it goes through the hidden-instruction scan (T-24) and a strict shape check."""
from __future__ import annotations

import re
import threading

from floormon.hardening.redaction import scrub
from floormon.kb.book import COMMON
from floormon.setup.drafter import scan
from floormon.similar import SYNONYMS, _ALIAS, canon

ALIAS_RX = re.compile(r"[a-z0-9฀-๿'\-]{3,20}")
PROPOSALS_MAX = 500
APPROVED_MAX = 300
_KNOWN = {a for a, _ in _ALIAS} | set(SYNONYMS)


class AliasError(ValueError):
    pass


_LOOKALIKE = str.maketrans({"а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y", "і": "i", "ѕ": "s"})   # Cyrillic letters that look Latin


def _who(actor: object) -> str:
    if not isinstance(actor, str) or not actor.strip():
        raise AliasError("bad_actor")
    import unicodedata
    plain = unicodedata.normalize("NFKD", actor)
    # drop look-alike tricks (zero-width, spaces, the COMBINING accents of Latin letters) but keep Thai vowel and tone marks: "ศิริ" and "ศรี" are two different people
    plain = "".join(ch for ch in plain if ch == " " or not (unicodedata.category(ch) in ("Cf", "Zs", "Cc") or (unicodedata.category(ch).startswith("M") and unicodedata.name(ch, "").startswith("COMBINING"))))
    who = " ".join(plain.split()).casefold().translate(_LOOKALIKE)
    if not who:
        raise AliasError("bad_actor")                                 # only invisible characters or accents
    return who


class AliasBook:
    def __init__(self) -> None:
        self.approved: dict[str, str] = {}               # shared with SimilarCases.aliases
        self._proposals: dict[int, dict] = {}
        self._next = 1
        self._lock = threading.Lock()

    def _check(self, alias: object, word: object) -> tuple[str, str]:
        if not isinstance(alias, str) or not isinstance(word, str):
            raise AliasError("bad_alias")
        alias = alias.strip().casefold()
        if word not in SYNONYMS or not ALIAS_RX.fullmatch(alias) or scan(alias):
            raise AliasError("bad_alias")
        if any(ch.isdigit() for ch in alias) or scrub(alias) != alias or ("฀" <= alias[0] <= "๿" and len(alias) < 4):
            raise AliasError("bad_alias")                         # a number, a key or a card is not a word; a three-letter Thai piece sits inside too many other words
        if alias in COMMON or alias in _KNOWN or alias in self.approved:
            raise AliasError("already_known_or_common")
        if any(a != alias and len(a) >= 3 and (a in alias or alias in a) for a in (*_KNOWN, *self.approved)):
            raise AliasError("overlaps_a_known_word")             # a longer/shorter form of a known word is how a wrong merge starts
        return alias, word

    def propose(self, question: object, case_text: object, word: object, *, by: str) -> list[dict]:
        """Candidate aliases for `word` from the words of `question` that the case does not have.  Returns the new proposals (possibly none)."""
        if scan(question) or scan(case_text):                     # the whole text is read first: a sentence that tries to instruct gives no proposals at all
            return []
        q, c = canon(question, self.approved).split(), set(canon(case_text, self.approved).split())
        if not isinstance(word, str) or (word not in c and word not in canon(case_text, self.approved)):
            return []                                             # the case must really be about the word: a hostile ticket cannot pair an unrelated word with "print"
        made = []
        with self._lock:
            for token in dict.fromkeys(q):
                if token in c or token in COMMON:
                    continue
                try:
                    alias, canonical = self._check(token, word)
                except AliasError:
                    continue
                if any(p["alias"] == alias and p["status"] == "proposed" for p in self._proposals.values()) or len(self._proposals) >= PROPOSALS_MAX:
                    continue
                row = {"id": self._next, "alias": alias, "word": canonical, "by": str(by)[:64], "who": _who(by), "status": "proposed"}
                self._proposals[self._next] = row
                self._next += 1
                made.append(dict(row))
        return made

    def pending(self) -> list[dict]:
        with self._lock:
            return [dict(p) for p in self._proposals.values() if p["status"] == "proposed"]

    def approve(self, number: int, actor: str) -> dict:
        _who(actor)
        with self._lock:
            row = self._proposals.get(number)
            if row is None or row["status"] != "proposed":
                raise AliasError("not_found")
            if row["who"] == _who(actor):
                raise AliasError("not_by_the_proposer")           # a second person, whatever the capital letters or spaces
            if len(self.approved) >= APPROVED_MAX:
                raise AliasError("too_many")
            alias, word = self._check(row["alias"], row["word"])  # checked again: the table may have changed
            self.approved[alias] = word
            row.update(status="approved", decided_by=str(actor)[:64])
            return dict(row)

    def reject(self, number: int, actor: str) -> dict:
        _who(actor)
        with self._lock:
            row = self._proposals.get(number)
            if row is None or row["status"] != "proposed":
                raise AliasError("not_found")
            row.update(status="rejected", decided_by=str(actor)[:64])
            return dict(row)
