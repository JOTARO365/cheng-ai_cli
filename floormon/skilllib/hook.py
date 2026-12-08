"""The look-up before diagnosis (T-52).  A ticket is turned into a fingerprint from structured fields; a matching ACTIVE card of the department (or a global one) is
used and the model is not asked for a new way; no match is written to the problem table.  Each step of a card is checked against what the asking person may use,
before anything is run, and an outcome is written back to the card's stats."""
from __future__ import annotations

from typing import Any, Callable

from floormon.skilllib.card import CardError, fingerprint
from floormon.skilllib.library import Library


def plan_for(lib: Library, dept: str, fields: dict[str, Any], *, allowed_tools: frozenset[str], ask_model: Callable[[], Any]) -> dict:
    """Returns {"source": "card"|"model"|"refused", ...}.  `ask_model` is called only when there is no usable card."""
    try:
        fp = fingerprint(fields)
    except CardError:
        return {"source": "model", "plan": ask_model(), "note": "no structured fields to look up"}
    card = lib.find(dept, fp)
    if card is None:
        lib.note_problem(dept, fp)
        return {"source": "model", "plan": ask_model(), "fingerprint": fp}
    denied = [s["tool"] for s in card.steps if s["kind"] == "tool" and s["tool"] not in allowed_tools]
    if denied:
        return {"source": "refused", "card": card.id, "why": "the card uses tools this person may not use", "tools": sorted(set(denied))}
    return {"source": "card", "card": card.id, "version": card.version, "tier": card.tier, "steps": [dict(s) for s in card.steps],
            "stats": lib.stats(dept, card.id)}


def report(lib: Library, dept: str, card_id: str, ok: bool) -> dict:
    lib.record(dept, card_id, ok)
    return lib.stats(dept, card_id)
