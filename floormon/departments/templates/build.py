from __future__ import annotations

import re
from pathlib import Path

from floormon.departments.core import DeptConfig, DeptError, parse_departments

TEMPLATES = ("general", "technical")
FOLDER = Path(__file__).resolve().parents[3] / "dept_templates"
OVERRIDABLE = ("name", "data_class", "isolation", "persona", "accepts_handoff_from", "llm_policy", "channels")
_ID = re.compile(r"[a-z][a-z0-9_]{1,31}")


class TemplateError(ValueError):
    pass


def load_template(kind: object, folder: Path | None = None) -> dict:
    if kind not in TEMPLATES:
        raise TemplateError("unknown_template")
    import yaml
    data = yaml.safe_load(((folder or FOLDER) / f"{kind}.yaml").read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("kind") != kind:
        raise TemplateError("template_broken")
    return data


def build_department(kind: object, dept_id: object, overrides: dict | None = None, *, existing: DeptConfig | None = None, dev_mode: bool = False,
                     folder: Path | None = None) -> dict:
    """The row for departments.yaml, built from a template.  Only a short list of fields may be overridden: tools never can be, so a request
    cannot give a department more than its template does.  The row goes through the same checks as the whole file."""
    if not isinstance(dept_id, str) or not _ID.fullmatch(dept_id):
        raise TemplateError("id_bad")
    if existing is not None and existing.get(dept_id) is not None:
        raise TemplateError("already_exists")
    template = load_template(kind, folder)
    over = overrides or {}
    if not isinstance(over, dict) or set(over) - set(OVERRIDABLE):
        raise TemplateError("override_not_allowed")
    row = {k: v for k, v in template.items() if k != "kind"}
    row.update(over)
    row["id"] = dept_id
    row.setdefault("name", dept_id)
    try:
        rows = [dict(r) for r in _rows(existing)] + [row]
        parse_departments(rows, dev_mode=dev_mode)
    except DeptError as err:
        raise TemplateError(err.args[0]) from None
    return row


def _rows(config: DeptConfig | None) -> list[dict]:
    if config is None:
        return []
    return [{"id": d.id, "name": d.name, "data_class": d.data_class, "isolation": d.isolation, "tools": list(d.tools), "persona": d.persona,
             "llm_policy": {"provider": d.llm}, "channels": {"tunnel": d.tunnel}, "accepts_handoff_from": sorted(d.accepts_from)} for d in config.departments.values()]
