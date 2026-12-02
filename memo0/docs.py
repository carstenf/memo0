"""Documents: SQLite index in the vault (documents, pages, chunks + FTS5 + BGE-M3 vectors), originals as PDF,
OCR for pages without text. Search is hybrid (vectors + BM25, fused with RRF) as in memory1.
"""
import hashlib
import re
import sqlite3
from contextlib import contextmanager

import httpx
import numpy as np
import pymupdf

from .config import DOC_TYPES, INBOX, PLAIN

DOCS = PLAIN / "docs"
ORIG = DOCS / "originals"
DB = DOCS / "docs.db"
EMBED_URL = "http://embed:8000/embed"
DIM = 1024
MAX_PDF_BYTES = 25 * 1024 * 1024
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
  doc_id TEXT PRIMARY KEY, title TEXT NOT NULL, type TEXT NOT NULL,
  valid_from TEXT, valid_to TEXT, status TEXT NOT NULL DEFAULT 'active',
  replaced_by TEXT, note TEXT, filename TEXT, sha256 TEXT UNIQUE NOT NULL,
  pages INTEGER NOT NULL, source TEXT, added_at TEXT NOT NULL DEFAULT (datetime('now')));
CREATE TABLE IF NOT EXISTS pages (
  doc_id TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
  page INTEGER NOT NULL, text TEXT NOT NULL, ocr INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (doc_id, page));
CREATE TABLE IF NOT EXISTS chunks (
  id INTEGER PRIMARY KEY, doc_id TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
  page INTEGER NOT NULL, chunk_no INTEGER NOT NULL, text TEXT NOT NULL, emb BLOB NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, content='chunks', content_rowid='id',
  tokenize='unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
  INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text); END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
  INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.id, old.text); END;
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


def chunk_page(text: str, size: int = 1200, overlap: int = 200) -> list[str]:
    paras = [p.strip() for p in re.split(r"\n\s*\n", re.sub(r"[ \t]+", " ", text)) if p.strip()]
    chunks, cur = [], ""
    for p in paras:
        while len(p) > size:  # very long paragraph: hard split
            chunks += [cur] if cur else []
            chunks.append(p[:size])
            cur, p = "", p[size - overlap:]
        if cur and len(cur) + len(p) + 2 > size:
            chunks.append(cur)
            cur = cur[-overlap:]
        cur = f"{cur}\n\n{p}" if cur else p
    return chunks + ([cur] if cur else [])


def embed(texts: list[str]) -> np.ndarray:
    out = []
    for i in range(0, len(texts), 32):
        r = httpx.post(EMBED_URL, json={"texts": texts[i:i + 32]}, timeout=600)
        r.raise_for_status()
        out.extend(r.json()["vectors"])
    return np.asarray(out, dtype=np.float32).reshape(-1, DIM)


def check_meta(title, doc_type, valid_from, valid_to):
    if not title or len(title) > 200:
        raise IngestError("title required (max 200 chars)")
    if doc_type not in DOC_TYPES:
        raise IngestError(f"type must be one of {', '.join(DOC_TYPES)}")
    if any(d and not _DATE.match(d) for d in (valid_from, valid_to)):
        raise IngestError("dates must be YYYY-MM-DD")


def ingest_pdf(data: bytes, title: str, doc_type: str, valid_from=None, valid_to=None, replaces=None,
               note=None, filename=None, source="web") -> dict:
    title = (title or "").strip()
    check_meta(title, doc_type, valid_from, valid_to)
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
    chunks = [(i + 1, n, c) for i, (t, _) in enumerate(pages) for n, c in enumerate(chunk_page(t))]
    vecs = embed([c for _, _, c in chunks])
    path = ORIG / f"{doc_id}.pdf"
    with db() as conn:
        path.write_bytes(data)
        try:
            conn.execute("INSERT INTO documents(doc_id,title,type,valid_from,valid_to,note,filename,sha256,pages,"
                         "source) VALUES (?,?,?,?,?,?,?,?,?,?)", (doc_id, title, doc_type, valid_from or None,
                         valid_to or None, note or None, filename, sha, len(pages), source))
            conn.executemany("INSERT INTO pages(doc_id,page,text,ocr) VALUES (?,?,?,?)",
                             [(doc_id, i + 1, t, ocr) for i, (t, ocr) in enumerate(pages)])
            conn.executemany("INSERT INTO chunks(doc_id,page,chunk_no,text,emb) VALUES (?,?,?,?,?)",
                             [(doc_id, pg, n, c, vecs[j].tobytes()) for j, (pg, n, c) in enumerate(chunks)])
            if replaces:
                conn.execute("UPDATE documents SET status='replaced', replaced_by=? WHERE doc_id=?", (doc_id, replaces))
        except Exception:
            path.unlink(missing_ok=True)
            raise
    return {"ok": True, "doc_id": doc_id, "title": title, "type": doc_type, "pages": len(pages),
            "chunks": len(chunks), "replaced": replaces or None,
            "ocr_pages": [i + 1 for i, (_, ocr) in enumerate(pages) if ocr],
            "pages_without_text": [i + 1 for i, (t, _) in enumerate(pages) if not t.strip()]}


def ingest_inbox(filename: str, title, doc_type, valid_from=None, valid_to=None, replaces=None, note=None) -> dict:
    """Ingest a PDF from the exchange folder into the vault; the source file is deleted after success."""
    src = INBOX / filename
    if "/" in filename or filename.startswith(".") or not src.is_file():
        raise IngestError(f"no file {filename!r} in the exchange folder: ask the owner for the exact filename, "
                          "or the owner uses the upload page (settings page)")
    res = ingest_pdf(src.read_bytes(), title, doc_type, valid_from, valid_to, replaces, note, filename, "inbox")
    src.unlink()
    return {**res, "inbox": f"{filename} was deleted from the exchange folder; the plaintext now lies only in the vault"}


def search(query: str, k: int = 5, include_replaced: bool = False, doc_type: str | None = None) -> list[dict]:
    k, ranks = max(1, min(int(k), 20)), {}
    words = re.findall(r"\w+", query)[:20]
    with db() as conn:
        rows = conn.execute("SELECT id, emb FROM chunks").fetchall()  # per query: a personal archive is small
        if rows:
            mat = np.frombuffer(b"".join(r["emb"] for r in rows), dtype=np.float32).reshape(-1, DIM)
            sims = mat @ embed([query])[0]
            for r, idx in enumerate(np.argsort(-sims)[:50]):
                ranks[rows[idx]["id"]] = 1 / (60 + r)
        if words:
            for r, row in enumerate(conn.execute(
                    "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts) LIMIT 50",
                    (" OR ".join(f'"{w}"' for w in words),))):
                ranks[row[0]] = ranks.get(row[0], 0) + 1 / (60 + r)
        out = []
        for cid in sorted(ranks, key=ranks.get, reverse=True):
            row = conn.execute(
                "SELECT c.doc_id, c.page, d.title, d.type, d.status, d.replaced_by, d.valid_from, d.valid_to, c.text "
                "FROM chunks c JOIN documents d USING(doc_id) WHERE c.id=?", (cid,)).fetchone()
            if row and (include_replaced or row["status"] == "active") and (not doc_type or row["type"] == doc_type):
                out.append({**dict(row), "score": round(ranks[cid], 4), "text": row["text"][:700]})
                if len(out) >= k:
                    break
    return out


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


def get_doc(conn, doc_id: str):
    d = conn.execute("SELECT * FROM documents WHERE doc_id=?", (doc_id,)).fetchone()
    if not d:
        raise ValueError("unknown doc_id")
    return d


def chain(conn, doc_id: str) -> list[str]:
    """doc_id and the documents that replace it, in order (stops at a repeat)."""
    ids = [doc_id]
    while (r := conn.execute("SELECT replaced_by FROM documents WHERE doc_id=?", (ids[-1],)).fetchone()) and r[0] \
            and r[0] not in ids:
        ids.append(r[0])
    return ids


def current_version(doc_id: str) -> str:
    """End of the replacement chain (doc_id itself if it is not replaced)."""
    with db() as conn:
        return chain(conn, doc_id)[-1]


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
        d = get_doc(conn, doc_id)
        pages = parse_pages(spec, d["pages"])
        rows = conn.execute(f"SELECT page, text FROM pages WHERE doc_id=? AND page IN ({','.join('?' * len(pages))}) "
                            "ORDER BY page", (doc_id, *pages)).fetchall()
    return {"doc_id": doc_id, "title": d["title"], "status": d["status"], "replaced_by": d["replaced_by"],
            "pages_total": d["pages"], "pages": [{"page": r["page"], "text": r["text"]} for r in rows]}


def page_image(doc_id: str, page: int) -> bytes:
    """PNG of one page of the original (150 dpi)."""
    with db() as conn:
        n = get_doc(conn, doc_id)["pages"]
    if not 1 <= int(page) <= n:
        raise ValueError(f"page must be 1-{n}")
    return pymupdf.open(ORIG / f"{doc_id}.pdf")[int(page) - 1].get_pixmap(dpi=150).tobytes("png")


def set_meta(doc_id: str, replaces=None, **meta) -> dict:
    """Change the given metadata fields (None = unchanged); replaces=<old doc_id> marks the old one replaced."""
    meta = {k: v for k, v in meta.items() if v is not None}
    with db() as conn:
        new = {**dict(get_doc(conn, doc_id)), **meta}
        check_meta(new["title"], new["type"], new["valid_from"], new["valid_to"])
        if replaces:
            get_doc(conn, replaces)
            if replaces in chain(conn, doc_id):
                raise IngestError(f"replacement cycle: {replaces} is {doc_id} or already replaces it; nothing changed - "
                                  "check the direction with the owner")
            conn.execute("UPDATE documents SET status='replaced', replaced_by=? WHERE doc_id=?", (doc_id, replaces))
        if meta:
            conn.execute(f"UPDATE documents SET {', '.join(f'{k}=?' for k in meta)} WHERE doc_id=?",
                         (*meta.values(), doc_id))
        return dict(get_doc(conn, doc_id))


def remove(doc_id: str) -> dict:
    """Delete index rows and original; a document it replaced becomes active again."""
    with db() as conn:
        d = get_doc(conn, doc_id)
        back = [r[0] for r in conn.execute("SELECT doc_id FROM documents WHERE replaced_by=?", (doc_id,))]
        conn.execute("UPDATE documents SET status='active', replaced_by=NULL WHERE replaced_by=?", (doc_id,))
        conn.execute("DELETE FROM documents WHERE doc_id=?", (doc_id,))
    (ORIG / f"{doc_id}.pdf").unlink(missing_ok=True)
    conn = sqlite3.connect(DB)
    # FTS5 'delete' (trigger chunks_ad) only adds delete markers, the old tokens stay in its segments: rebuild them
    conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('rebuild')")
    conn.commit()
    conn.execute("VACUUM")  # no text of the removed document stays in free pages of docs.db
    conn.close()
    return {"doc_id": doc_id, "title": d["title"], "active_again": back}
