"""memo0-migrate <src> [--dry-run]: one-time copy of a memory1 copy into this instance; <src> is only read.

<src> (memory1 layout): wiki/ (git repo), docs/index/docs.db + docs/originals/, facts.zip (Hindsight transfer
archive of memory1's bank). Pages and documents are copied as they are (incl. chunk vectors: same bge-m3 model;
doc ids stay the same); facts go in through Hindsight's /transfer/import (merge, no LLM; keeps types, dates,
entities). memory1:// pointers in pages and facts become memo0:// (same doc/<id> and wiki/<path> form).
Prints {"pages": n, "docs": n, "facts": n}.
"""
import io
import json
import shutil
import sqlite3
import sys
import time
import zipfile
from pathlib import Path

import httpx

from . import docs
from .config import CFG, HINDSIGHT_URL, WIKI
from .mcp import _client, commit, vault_unlocked, write_file

BANK = f"{HINDSIGHT_URL}/v1/default/banks/{CFG['hindsight_bank']}"


def pointers(data: bytes) -> bytes:
    return data.replace(b"memory1://", b"memo0://").replace(b"memory1:\\/\\/", b"memo0:\\/\\/")  # JSON may escape /


def copy_docs(m1, rows, originals: Path):
    with docs.db() as conn:
        for r in rows:
            d = dict(r)
            if conn.execute("SELECT 1 FROM documents WHERE doc_id=?", (d["doc_id"],)).fetchone():
                continue
            cols = [c for c in ("doc_id", "title", "type", "valid_from", "valid_to", "status", "replaced_by", "note",
                                "filename", "sha256", "pages", "source", "added_at") if c in d]
            conn.execute(f"INSERT INTO documents({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                         [d[c] for c in cols])
            conn.executemany("INSERT INTO pages(doc_id,page,text) VALUES (?,?,?)",
                             m1.execute("SELECT doc_id, page, text FROM pages WHERE doc_id=?", (d["doc_id"],)))
            conn.executemany("INSERT INTO chunks(doc_id,page,chunk_no,text,emb) VALUES (?,?,?,?,?)", m1.execute(
                "SELECT doc_id, page, chunk_no, text, emb FROM chunks WHERE doc_id=?", (d["doc_id"],)))
            shutil.copyfile(originals / f"{d['doc_id']}.pdf", docs.ORIG / f"{d['doc_id']}.pdf")


def import_facts(archive: Path):
    buf = io.BytesIO()  # the rewritten archive stays in RAM: no plaintext copy outside the vault
    with zipfile.ZipFile(archive) as src, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
        for name in src.namelist():
            out.writestr(name, pointers(src.read(name)))
    with httpx.Client(timeout=600) as c:
        r = c.post(f"{BANK}/transfer/import", params={"mode": "merge"}, files={"file": ("facts.zip", buf.getvalue())})
        r.raise_for_status()
        op = f"{BANK}/operations/{r.json()['operation_id']}"
        while (st := c.get(op).json())["status"] in ("pending", "processing"):
            time.sleep(1)
        if st["status"] != "completed":
            sys.exit(f"fact import {st['status']}: {st.get('error_message')}")


def main():
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(__doc__)
    src, dry = Path(sys.argv[1]), "--dry-run" in sys.argv
    if not vault_unlocked():
        sys.exit("vault is locked")
    pages = sorted(str(p.relative_to(src / "wiki")) for p in (src / "wiki").rglob("*.md")
                   if ".git" not in p.relative_to(src / "wiki").parts)
    m1 = sqlite3.connect(f"file:{src / 'docs' / 'index' / 'docs.db'}?immutable=1", uri=True)
    m1.row_factory = sqlite3.Row
    rows = m1.execute("SELECT * FROM documents").fetchall()
    with zipfile.ZipFile(src / "facts.zip") as z:
        facts = json.loads(z.read("manifest.json"))["fact_count"]
    if not dry:
        _client.set("memo0-migrate")
        for rel in pages:
            write_file(WIKI / rel, pointers((src / "wiki" / rel).read_bytes()))
        commit("migrate wiki from memory1", *pages)
        copy_docs(m1, rows, src / "docs" / "originals")
        import_facts(src / "facts.zip")
    print(json.dumps({"pages": len(pages), "docs": len(rows), "facts": facts}))
