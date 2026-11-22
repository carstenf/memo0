"""Documents: SQLite index in the vault (documents, pages + FTS5), originals as PDF, OCR for pages without text."""
import hashlib
import re
import sqlite3
from contextlib import contextmanager

import pymupdf

from .config import DOC_TYPES, PLAIN

DOCS = PLAIN / "docs"
ORIG = DOCS / "originals"
DB = DOCS / "docs.db"
MAX_PDF_BYTES = 25 * 1024 * 1024
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
  doc_id TEXT PRIMARY KEY, title TEXT NOT NULL, type TEXT NOT NULL,
  valid_from TEXT, valid_to TEXT, status TEXT NOT NULL DEFAULT 'active',
  replaced_by TEXT, note TEXT, filename TEXT, sha256 TEXT UNIQUE NOT NULL,
  pages INTEGER NOT NULL, source TEXT, added_at TEXT NOT NULL DEFAULT (datetime('now')));
CREATE TABLE IF NOT EXISTS pages (
  id INTEGER PRIMARY KEY, doc_id TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
  page INTEGER NOT NULL, text TEXT NOT NULL, ocr INTEGER NOT NULL DEFAULT 0, UNIQUE (doc_id, page));
CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(text, content='pages', content_rowid='id',
  tokenize='unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS pages_ai AFTER INSERT ON pages BEGIN
  INSERT INTO pages_fts(rowid, text) VALUES (new.id, new.text); END;
CREATE TRIGGER IF NOT EXISTS pages_ad AFTER DELETE ON pages BEGIN
  INSERT INTO pages_fts(pages_fts, rowid, text) VALUES ('delete', old.id, old.text); END;
"""


class IngestError(ValueError):
    pass


@contextmanager
def db():
    """One transaction; the connection is closed at once so no file stays open when the vault locks."""
    ORIG.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB)
    try:
        conn.executescript(SCHEMA)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        with conn:
            yield conn
    finally:
        conn.close()


def page_texts(doc) -> list[tuple[str, bool]]:
    """Text per page; a page without a text layer is OCRed with the local Tesseract (deu+eng)."""
    out = []
    for page in doc:
        text = page.get_text("text")
        if text.strip():
            out.append((text, False))
        else:
            out.append((page.get_text("text", textpage=page.get_textpage_ocr(language="deu+eng", dpi=300,
                                                                             full=True)), True))
    return out


def ingest_pdf(data: bytes, title: str, doc_type: str, valid_from=None, valid_to=None, replaces=None,
               note=None, filename=None, source="web") -> dict:
    title = (title or "").strip()
    if not title or len(title) > 200:
        raise IngestError("title required (max 200 chars)")
    if doc_type not in DOC_TYPES:
        raise IngestError(f"type must be one of {', '.join(DOC_TYPES)}")
    if any(d and not _DATE.match(d) for d in (valid_from, valid_to)):
        raise IngestError("dates must be YYYY-MM-DD")
    if len(data) > MAX_PDF_BYTES or not data.startswith(b"%PDF"):
        raise IngestError("not a PDF or larger than 25 MB")
    sha = hashlib.sha256(data).hexdigest()
    doc_id = "doc-" + sha[:10]
    with db() as conn:
        if conn.execute("SELECT 1 FROM documents WHERE sha256=?", (sha,)).fetchone():
            raise IngestError(f"already stored as {doc_id}")
        if replaces and not conn.execute("SELECT 1 FROM documents WHERE doc_id=?", (replaces,)).fetchone():
            raise IngestError(f"replaces: unknown doc_id {replaces}")
        try:
            pages = page_texts(pymupdf.open(stream=data, filetype="pdf"))
        except RuntimeError:
            raise IngestError("PDF could not be read") from None
        path = ORIG / f"{doc_id}.pdf"
        path.write_bytes(data)
        try:
            conn.execute("INSERT INTO documents(doc_id,title,type,valid_from,valid_to,note,filename,sha256,pages,"
                         "source) VALUES (?,?,?,?,?,?,?,?,?,?)", (doc_id, title, doc_type, valid_from or None,
                         valid_to or None, note or None, filename, sha, len(pages), source))
            conn.executemany("INSERT INTO pages(doc_id,page,text,ocr) VALUES (?,?,?,?)",
                             [(doc_id, i + 1, t, ocr) for i, (t, ocr) in enumerate(pages)])
            if replaces:
                conn.execute("UPDATE documents SET status='replaced', replaced_by=? WHERE doc_id=?", (doc_id, replaces))
        except Exception:
            path.unlink(missing_ok=True)
            raise
    return {"ok": True, "doc_id": doc_id, "title": title, "type": doc_type, "pages": len(pages),
            "replaced": replaces or None, "ocr_pages": [i + 1 for i, (_, ocr) in enumerate(pages) if ocr],
            "pages_without_text": [i + 1 for i, (t, _) in enumerate(pages) if not t.strip()]}


def search(query: str, k: int = 5, include_replaced: bool = False, doc_type: str | None = None) -> list[dict]:
    words = re.findall(r"\w+", query)[:20]
    if not words:
        return []
    sql = ("SELECT p.doc_id, p.page, d.title, d.type, d.status, d.replaced_by, d.valid_from, d.valid_to, "
           "snippet(pages_fts, 0, '', '', ' ... ', 60) AS text FROM pages_fts JOIN pages p ON p.id = pages_fts.rowid "
           "JOIN documents d USING(doc_id) WHERE pages_fts MATCH ?")
    args = [" OR ".join(f'"{w}"' for w in words)]
    if not include_replaced:
        sql += " AND d.status = 'active'"
    if doc_type:
        sql += " AND d.type = ?"
        args.append(doc_type)
    with db() as conn:
        rows = conn.execute(sql + " ORDER BY bm25(pages_fts) LIMIT ?", (*args, max(1, min(int(k), 20)))).fetchall()
    return [dict(r) for r in rows]


def list_docs(doc_type=None, status=None, title_contains=None) -> list[dict]:
    sql = ("SELECT doc_id, title, type, valid_from, valid_to, status, replaced_by, pages, added_at, note, source "
           "FROM documents WHERE 1=1")
    args = []
    for cond, val in (("type=?", doc_type), ("status=?", status)):
        if val:
            sql += f" AND {cond}"
            args.append(val)
    if title_contains:
        sql += " AND lower(title) LIKE ?"
        args.append(f"%{title_contains.lower()}%")
    with db() as conn:
        return [dict(r) for r in conn.execute(sql + " ORDER BY type, title, valid_from", args)]


def parse_pages(spec: str, n: int) -> list[int]:
    pages = set()
    for part in str(spec).replace(" ", "").split(","):
        if "-" in part:
            a, b = part.split("-", 1)
            pages.update(range(int(a), int(b) + 1))
        elif part:
            pages.add(int(part))
    pages = sorted(p for p in pages if 1 <= p <= n)
    if not pages:
        raise ValueError(f"no valid pages (document has {n})")
    if len(pages) > 10:
        raise ValueError("max 10 pages per call")
    return pages


def read_pages(doc_id: str, spec: str) -> dict:
    with db() as conn:
        d = conn.execute("SELECT * FROM documents WHERE doc_id=?", (doc_id,)).fetchone()
        if not d:
            raise ValueError("unknown doc_id")
        pages = parse_pages(spec, d["pages"])
        rows = conn.execute(f"SELECT page, text FROM pages WHERE doc_id=? AND page IN ({','.join('?' * len(pages))}) "
                            "ORDER BY page", (doc_id, *pages)).fetchall()
    return {"doc_id": doc_id, "title": d["title"], "status": d["status"], "replaced_by": d["replaced_by"],
            "pages_total": d["pages"], "pages": [{"page": r["page"], "text": r["text"]} for r in rows]}
