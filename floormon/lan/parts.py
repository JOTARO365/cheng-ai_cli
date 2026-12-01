"""The parts of the staff page IT can switch on and off.

``guides`` stays off until IT turns it on: guides are reviewed for IT and the AI
first, and showing them to staff is a further step.  The others are on unless
switched off.
"""
from __future__ import annotations

PARTS = ("report", "mine", "answers", "news", "guides")
OFF_UNTIL_CHOSEN = frozenset({"guides"})


def chosen(kept: object) -> dict:
    """Every part, from whatever was kept or sent."""
    kept = kept if isinstance(kept, dict) else {}
    return {name: kept.get(name) is True if name in OFF_UNTIL_CHOSEN else kept.get(name) is not False
            for name in PARTS}
