"""One department's documents and index: <root>/<dept>/docs/ and <root>/<dept>/index.db.  The index is its own file, not a shared
collection filtered by a label.  Search is trigram full text (it finds Thai without a word breaker; how well is not measured).
Every answer carries where it came from, and "not found in the department's documents" is an answer."""
from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

NOT_FOUND = "not_found_in_department_documents"
CHUNK_MAX = 800
FILE_MAX = 2 * 1024 * 1024
FILES_MAX = 2000
HITS_MAX = 8
SUFFIXES = (".txt", ".md")
_DEPT = re.compile(r"[a-z][a-z0-9_]{1,31}")
_MARKS = re.compile(r'["\'*^():{}\[\]~\\]')


class RagError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Hit:
    source: str
    position: int
    text: str


class RagIndex:
    def __init__(self, root: Path, dept: str) -> None:
        if not isinstance(dept, str) or not _DEPT.fullmatch(dept):
            raise RagError("bad_department")
        self.dept = dept
        self.folder = (Path(root).resolve() / dept)
        self.docs = self.folder / "docs"
        self.db = self.folder / "index.db"

    def _connect(self) -> sqlite3.Connection:
        self.folder.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.db)
        con.execute("create virtual table if not exists chunk using fts5(text, source unindexed, position unindexed, tokenize='trigram')")
        return con

    def _inside(self, path: Path) -> bool:
        try:
            return path.resolve().is_relative_to(self.docs.resolve())
        except OSError:
            return False

    def ingest(self) -> dict:
        """Read the documents of this department and rebuild its index.  A file outside docs/ (a link that leaves it), too large, or of
        another kind is skipped and counted, never read."""
        self.docs.mkdir(parents=True, exist_ok=True)
        done = skipped = chunks = 0
        con = self._connect()
        con.execute("delete from chunk")
        for path in sorted(self.docs.rglob("*"))[:FILES_MAX]:
            if not path.is_file():
                continue
            if path.suffix.lower() not in SUFFIXES or path.is_symlink() or not self._inside(path) or path.stat().st_size > FILE_MAX:
                skipped += 1
                continue
            name = path.relative_to(self.docs).as_posix()
            text = path.read_text(encoding="utf-8", errors="replace")
            for n, piece in enumerate(self._split(text)):
                con.execute("insert into chunk(text, source, position) values (?, ?, ?)", (piece, name, n))
                chunks += 1
            done += 1
        con.commit()
        con.close()
        return {"files": done, "skipped": skipped, "chunks": chunks}

    @staticmethod
    def _split(text: str) -> list[str]:
        out: list[str] = []
        for para in re.split(r"\n\s*\n", text):
            para = para.strip()
            while len(para) > CHUNK_MAX:
                out.append(para[:CHUNK_MAX])
                para = para[CHUNK_MAX:]
            if para:
                out.append(para)
        return out

    def search(self, query: object, limit: int = 5) -> list[Hit]:
        if not isinstance(query, str):
            return []
        words = [w for w in _MARKS.sub(" ", query).split() if len(w) >= 3][:8]        # the trigram index needs three characters
        if not words or not self.db.is_file():
            return []
        con = self._connect()
        try:
            match = " OR ".join('"' + w.replace('"', "") + '"' for w in words)
            rows = con.execute("select source, position, text from chunk where chunk match ? order by rank limit ?", (match, max(1, min(int(limit), HITS_MAX)))).fetchall()
        finally:
            con.close()
        return [Hit(s, int(p), t) for s, p, t in rows]

    def answer(self, query: object) -> dict:
        hits = self.search(query)
        if not hits:
            return {"found": False, "note": NOT_FOUND, "sources": []}
        from floormon.rag import flags_of                              # a passage that tries to instruct is reported, and its text is not handed on (T-24 scan)
        out = []
        for h in hits:
            flagged = flags_of(h.text)
            out.append({"source": h.source, "position": h.position, "text": "" if flagged else h.text, "flagged": flagged})
        return {"found": True, "note": "", "untrusted": True, "sources": out}
