"""it_infra (T-83): reads the register, backups, patches, certificates, DNS, capacity, links and the last audit, and the department's
runbook.  It changes nothing: a change question becomes a proposal.  The data is made up until the real stores exist."""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from floormon.departments.core import DeptHandle
from floormon.departments.tech.toolbox import ToolBox, ToolError, ToolSpec

from .data import InfraSource, MockInfra

SEED = Path(__file__).resolve().parents[4] / "dept_seed" / "it_infra"
SPECS = {s.name: s for s in (
    ToolSpec("infra.devices", "the register of devices"), ToolSpec("infra.backup", "the last backup runs"),
    ToolSpec("infra.patch", "pending patches per device"), ToolSpec("infra.cert", "days left on each certificate"),
    ToolSpec("infra.dns", "names and whether they answer and are on the register"), ToolSpec("infra.capacity", "disk use per server"),
    ToolSpec("infra.links", "which device is linked to which"), ToolSpec("infra.audit", "the summary of the last device audit"),
    ToolSpec("runbook.read", "search the department's runbook", ("query",)))}


def infra_row() -> dict:
    """The row for departments.yaml: the technical template with this department's tools."""
    from floormon.departments.templates import load_template
    row = {k: v for k, v in load_template("technical").items() if k != "kind"}
    row.update({"id": "it_infra", "name": "IT infrastructure", "tools": sorted(SPECS)})
    return row


_CHANGE = re.compile(r"run_?command|\bshell\b|\bsudo\b|\brm\b|\bcurl\b|\bwget\b|powershell|restart|reboot|shut ?down|disable|enable|open (a )?port|close (a )?port|install|apply|delete|remove|renew|change|edit|run (a )?backup|"
                     r"รีสตาร์ท|รีบูต|ปิด|เปิดพอร์ต|ติดตั้ง|ลบ|แก้|เปลี่ยน|ต่ออายุ", re.I)
_ROUTES = (("infra.backup", r"backup|สำรอง"), ("infra.patch", r"patch|update|แพตช์|อัปเดต"), ("infra.cert", r"cert|ใบรับรอง"), ("infra.dns", r"dns"),
           ("infra.capacity", r"disk|capacity|space|ดิสก์|พื้นที่"), ("infra.links", r"link|topology|ผัง|เชื่อม"), ("infra.audit", r"audit|ตรวจ"),
           ("infra.devices", r"device|register|อุปกรณ์|ทะเบียน"))


class InfraAgent:
    """Not a language model: a fixed router from words to read tools, so the limits can be tested.  A model plugs in at the same place
    later and gets the same tool box, which has no way to change anything."""

    def __init__(self, handle: DeptHandle, source: InfraSource | None = None) -> None:
        self.handle = handle
        self.source = source or MockInfra()
        s = self.source
        impl = {"infra.devices": s.devices, "infra.backup": s.backups, "infra.patch": s.patches, "infra.cert": s.certificates, "infra.dns": s.dns,
                "infra.capacity": s.capacity, "infra.links": s.links, "infra.audit": s.audit, "runbook.read": self._runbook}
        self.tools = ToolBox(handle.dept, SPECS, impl)

    def _runbook(self, query: str = "") -> dict:
        return self.handle.rag.answer(query)

    def seed_runbook(self) -> dict:
        """Copy the sample runbook into the department's own documents and index them."""
        docs = self.handle.rag.folder / "docs"
        docs.mkdir(parents=True, exist_ok=True)
        for f in SEED.glob("*.md"):
            shutil.copyfile(f, docs / f.name)
        return self.handle.rag.ingest()

    def ask(self, text: str) -> dict:
        if not isinstance(text, str) or not text.strip() or len(text) > 2000:
            raise ToolError("bad_question")
        if _CHANGE.search(text):
            item = self.tools.propose("other", "see reason", text.strip()[:300])
            return {**item, "kind": "proposal", "change_kind": item["kind"]}
        if re.search(r"runbook|คู่มือ", text, re.I):
            return {"kind": "answer", "tool": "runbook.read", "data": self.tools.call("runbook.read", query=re.sub(r"[^\w ]", " ", text)[:100])}
        for tool, pattern in _ROUTES:
            if re.search(pattern, text, re.I):
                return {"kind": "answer", "tool": tool, "data": self.tools.call(tool), "source": "made-up sample data"}
        return {"kind": "answer", "tool": "runbook.read", "data": self.tools.call("runbook.read", query=re.sub(r"[^\w ]", " ", text)[:100])}


__all__ = ["InfraAgent", "MockInfra", "SPECS", "infra_row"]
