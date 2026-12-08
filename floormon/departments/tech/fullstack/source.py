"""What it_fullstack may read: one code folder, one log folder, one read-only copy of a database and one deploy status file.
Every path is checked to stay inside its folder; every answer is cleaned of secrets and marked as untrusted text."""
from __future__ import annotations

import difflib
import os
import re
import sqlite3
import subprocess
from pathlib import Path

FILE_MAX = 200_000
HITS_MAX = 20
LOG_LINES = 200
ROWS_MAX = 100
_SELECT = re.compile(r"\s*select\b[^;]*;?\s*", re.I | re.S)
_SKIP = {".git", "node_modules", "__pycache__", ".venv"}
_TEXT = (".py", ".js", ".ts", ".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".cfg", ".ini", ".html", ".css", ".sql", ".rs", ".sh", ".ps1")


class SourceError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def clean(text: str, limit: int = 4000) -> str:
    from floormon.work import triage
    return triage.redact(text, limit, lines=True)


def inside(root: Path, rel: object) -> Path:
    if not isinstance(rel, str) or not rel or len(rel) > 200 or "\x00" in rel or Path(rel).is_absolute() or re.match(r"[A-Za-z]:", rel):
        raise SourceError("bad_path")
    full = (root / rel)
    try:
        resolved = full.resolve(strict=True)
    except OSError:
        raise SourceError("no_such_file") from None
    if root.resolve() not in resolved.parents or ".git" in resolved.relative_to(root.resolve()).parts:
        raise SourceError("outside_the_folder")
    return resolved


class FullstackSource:
    def __init__(self, repo: Path, logs: Path, db_copy: Path | None = None, deploy_status: Path | None = None) -> None:
        self.repo, self.logs, self.db_copy, self.deploy_file = Path(repo), Path(logs), db_copy, deploy_status

    def code_search(self, query: str = "") -> dict:
        if not query.strip():
            raise SourceError("empty_query")
        hits, needle = [], query.lower()
        for dirpath, dirs, files in os.walk(self.repo):
            dirs[:] = [d for d in dirs if d not in _SKIP]
            for name in files:
                path = Path(dirpath) / name
                if path.suffix.lower() not in _TEXT or path.is_symlink() or path.stat().st_size > FILE_MAX:
                    continue
                for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    if needle in line.lower():
                        hits.append({"file": path.relative_to(self.repo).as_posix(), "line": n, "text": clean(line, 200)})
                        if len(hits) >= HITS_MAX:
                            return {"hits": hits, "untrusted": True, "truncated": True}
        return {"hits": hits, "untrusted": True, "truncated": False}

    def code_read(self, path: str = "") -> dict:
        full = inside(self.repo, path)
        if not full.is_file() or full.stat().st_size > FILE_MAX:
            raise SourceError("not_readable")
        return {"path": path, "text": clean(full.read_text(encoding="utf-8", errors="replace"), 8000), "untrusted": True}

    def git_log(self) -> dict:
        """The last commits, read from the folder.  git is run with a fixed list of arguments, no remote and no credential."""
        env = {"PATH": os.environ.get("PATH", ""), "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(self.repo)}
        try:
            out = subprocess.run(["git", "--no-pager", "log", "-n", "20", "--format=%h %s"], cwd=self.repo, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            raise SourceError("git_unavailable") from None
        return {"commits": [clean(line, 200) for line in (out.stdout or "").splitlines()[:20]], "untrusted": True}

    def logs_read(self, name: str = "") -> dict:
        full = inside(self.logs, name)
        lines = full.read_text(encoding="utf-8", errors="replace").splitlines()[-LOG_LINES:]
        return {"name": name, "lines": [clean(x, 300) for x in lines], "untrusted": True}

    def db_query(self, sql: str = "") -> dict:
        """One SELECT on a read-only copy.  The file is opened read-only, so a write fails even if the check below were wrong."""
        if self.db_copy is None or not Path(self.db_copy).is_file():
            raise SourceError("no_database_copy")
        if not _SELECT.fullmatch(sql) or sql.count(";") > 1:
            raise SourceError("select_only")
        con = sqlite3.connect(f"file:{Path(self.db_copy).resolve().as_posix()}?mode=ro", uri=True)
        try:
            cur = con.execute(sql.strip().rstrip(";"))
            rows = [[clean(str(v), 120) for v in r] for r in cur.fetchmany(ROWS_MAX)]
            return {"columns": [d[0] for d in (cur.description or [])], "rows": rows, "untrusted": True}
        except sqlite3.Error:
            raise SourceError("query_failed") from None
        finally:
            con.close()

    def deploy_status(self) -> dict:
        import json
        if self.deploy_file is None or not Path(self.deploy_file).is_file():
            return {"known": False}
        try:
            data = json.loads(Path(self.deploy_file).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"known": False}
        return {"known": True, "version": clean(str(data.get("version", "")), 40), "state": clean(str(data.get("state", "")), 40)}

    def diff_text(self, path: str, new_text: str) -> str:
        full = inside(self.repo, path)
        old = full.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
        return "".join(difflib.unified_diff(old, new_text.splitlines(keepends=True), f"a/{path}", f"b/{path}"))
