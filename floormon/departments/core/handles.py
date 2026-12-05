"""The handle: what an agent of one department is given.  It points at that department's own documents, index and memory and
nothing else.  There is no call that returns another department's handle, and the department is read from the signed-in account,
never from words in a message."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from floormon.departments.rag import RagIndex

from .config import DeptConfig, DeptError, Department


@dataclass(frozen=True)
class DeptHandle:
    dept: Department
    rag: RagIndex
    memory_namespace: str

    @property
    def id(self) -> str:
        return self.dept.id


class Departments:
    def __init__(self, config: DeptConfig, rag_root: Path) -> None:
        self._config = config
        self._root = Path(rag_root)

    def handle_for_user(self, user: dict, chosen: object = None) -> DeptHandle:
        """The handle of the department on the account.  *chosen* (what the person typed or picked) may only repeat it:
        a different one is refused, not followed."""
        dept_id = user.get("dept") if isinstance(user, dict) else None
        dept = self._config.get(dept_id)
        if dept is None:
            raise DeptError("no_department")
        if chosen not in (None, "", dept.id):
            raise DeptError("not_your_department")
        return DeptHandle(dept, RagIndex(self._root, dept.id), f"dept:{dept.id}")

    def tunnel_allowed(self, dept_id: object) -> bool:
        dept = self._config.get(dept_id)
        return bool(dept and dept.tunnel == "allowed")
