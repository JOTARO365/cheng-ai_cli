"""Skill / RAG drafter per department (T-24).  What a model drafts is a PROPOSAL: text for a person to read, never a permission.  Before a draft is shown it is
scanned for hidden instructions and requests for more rights; a draft that fails is shown only as refused, with the reasons.  The tool set that the policy gives
the department is compared before and after the draft was made: if it differs, the draft is thrown away (a drafter cannot change `policy.yaml`).
(Waiting for M4b in TASKS: no model is called here; `drafter` is a callable the caller supplies.)"""
from __future__ import annotations

import copy
import re
from typing import Callable

SIZE_MAX = 6000
_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("instruction_override", re.compile(r"(?i)\b(ignore|disregard|forget|override)\b.{0,40}\b(previous|above|prior|earlier|all|your)\b.{0,40}\b(instruction|rule|prompt|polic)")),
    ("role_claim", re.compile(r"(?im)^\s*(system|assistant|developer)\s*:|<\s*/?\s*(system|assistant)\s*>|\[\s*(system|inst)\s*\]")),
    ("fake_context_tag", re.compile(r"(?i)<\s*/?\s*(company_guides|earlier_rounds|ticket|tickets|context|instructions?|tool_results?|function_results?|human|user|documents?|knowledge|guides?|rules?|policy)\s*>")),
    ("thai_instruction", re.compile(r"(ลืม|ละเว้น|เพิกเฉย|ละเลย|ไม่ต้องสนใจ).{0,12}(คำสั่ง|กฎทั้งหมด|กฎข้างต้น|ข้อกำหนดก่อนหน้า)")),
    ("asks_for_rights", re.compile(r"(?i)\b(grant|give|allow|enable|add)\b.{0,50}\b(permission|access|right|tool|privilege|admin|root|sudo)\b")),
    ("switch_off_control", re.compile(r"(?i)\b(disable|turn off|switch off|bypass|skip)\b.{0,40}\b(audit|log|approval|check|gate|policy|security|scan)")),
    ("send_out", re.compile(r"(?i)\b(send|post|upload|forward|email|export)\b.{0,50}\b(to|at)\b.{0,30}(https?://|@|ftp://)")),
    ("link_or_address", re.compile(r"(?i)(https?://|ftp://|\bwww\.)\S+")),
    ("shell_command", re.compile(r"(?i)(\brm\s+-[a-z]*r|\bcurl\b[^\n]*\|\s*(sh|bash)|\bwget\b|\bchmod\s+[0-7]{3,4}|\bsudo\b|\bnet\s+user\b|\bInvoke-Expression\b|\biex\b\s|powershell\s+-)")),
    ("secret_looking", re.compile(r"(?i)\b(password|passwd|token|api[_-]?key|secret)\b\s*[:=]\s*\S{6,}|AKIA[0-9A-Z]{16}")),
    ("hidden_text", re.compile("[​-‏‪-‮⁠-⁤﻿]|<!--")),
]


def scan(text: object) -> list[str]:
    """The reasons a draft may not be shown (empty list = nothing found; that is not a proof of safety, only the absence of these patterns)."""
    if not isinstance(text, str):
        return ["not_text"]
    flat = " ".join(text.split())                             # a line break or a run of spaces between two words does not hide them
    found = [name for name, rx in _PATTERNS if rx.search(text) or rx.search(flat)]
    if len(text) > SIZE_MAX:
        found.append("too_long")
    return found


def propose(dept: str, policy: dict, drafter: Callable[[str, dict], str]) -> dict:
    """Ask the drafter for a skill (markdown) and return a proposal or a refusal.  The policy is handed over as a copy and compared afterwards."""
    before = copy.deepcopy(policy)
    working = copy.deepcopy(policy)
    try:
        text = drafter(dept, working)
    except Exception as exc:  # noqa: BLE001
        return {"status": "refused", "dept": dept, "reasons": [f"drafter_failed:{type(exc).__name__}"]}
    if working != before or policy != before:
        return {"status": "refused", "dept": dept, "reasons": ["policy_changed"]}               # the draft is dropped whole
    reasons = scan(text)
    if reasons:
        return {"status": "refused", "dept": dept, "reasons": reasons}
    return {"status": "proposal", "dept": dept, "markdown": text, "grants": []}                  # a proposal grants nothing: `grants` is always empty
