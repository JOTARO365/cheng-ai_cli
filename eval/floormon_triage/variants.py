"""Candidate wordings of the first-look instructions, measured before one is used.

Only the sentence about when to hand a ticket to a person differs.
"""
from __future__ import annotations

from floormon.work import triage

# The sentence as it was when the first result was measured (docs/AI_EVAL.md).
V1 = ('Choose "human" when you are not sure, when hardware must be touched, when accounts, '
      "passwords, security incidents or data loss are involved, or when information is missing.\n")
# Bolder about how-to questions; the list of things that need a person is explicit.
V2 = ('Use the action "reply" for how-to questions and common application problems that the '
      "person can safely try on their own, even when some details are missing: give the safe "
      "steps first and say what to tell IT if they do not help. Use only steps that cannot lose "
      "data, change accounts or weaken protection.\n"
      'Choose "human" when hardware must be touched or may be damaged; when accounts, passwords, '
      "access rights, security incidents, lost or deleted data, buying or installing software are "
      "involved; when several people or a shared service are affected; when the ticket asks you "
      "to do something about another person's computer; or when no safe step exists.\n")
VERSIONS = {"v1": V1, "v2": V2}


def system(version: str, status: str) -> str:
    """The system's instructions with the chosen sentence in place of the current one."""
    current = triage.system_prompt(status)
    old = next((text for text in VERSIONS.values() if text in current), None)
    if old is None:
        raise ValueError("the instructions changed: add their wording here")
    return current.replace(old, VERSIONS[version])
