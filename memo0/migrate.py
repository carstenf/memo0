"""memo0-migrate <src> [--dry-run]: one-time copy of a memory1 copy into this instance; <src> is only read.

<src> (memory1 layout): wiki/ (git repo), docs/docs.db or docs/index/docs.db + docs/originals/, facts.jsonl
(one {"text": ..., "type": ..., "mentioned_at": ...} per line, exported from memory1's Hindsight bank).
Pages and documents are copied as they are (incl. chunk vectors: same bge-m3 model); facts are stored verbatim
(Hindsight "chunks" extraction, no LLM). Prints {"pages": n, "docs": n, "facts": n}.
"""
import json
import shutil
import sqlite3
import sys
from pathlib import Path

import httpx

from . import docs
from .config import CFG, HINDSIGHT_URL, WIKI
from .mcp import _client, commit, vault_unlocked, write_page

BANK = f"{HINDSIGHT_URL}/v1/default/banks/{CFG['hindsight_bank']}"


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


def import_facts(facts: list[dict]):
    with httpx.Client(timeout=600) as c:
        c.patch(f"{BANK}/config", json={"updates": {"retain_strategies": {
            "verbatim": {"retain_extraction_mode": "chunks"}}}}).raise_for_status()
        for i in range(0, len(facts), 50):
            items = [{"content": f["text"], "strategy": "verbatim", "context": "source=memory1",
                      **({"timestamp": f["mentioned_at"]} if f.get("mentioned_at") else {})} for f in facts[i:i + 50]]
            c.post(f"{BANK}/memories", json={"async": False, "items": items}).raise_for_status()


def main():
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(__doc__)
    src, dry = Path(sys.argv[1]), "--dry-run" in sys.argv
    if not vault_unlocked():
        sys.exit("vault is locked")
    pages = sorted(str(p.relative_to(src / "wiki")) for p in (src / "wiki").rglob("*.md")
                   if ".git" not in p.relative_to(src / "wiki").parts)
    dbp = next(p for p in (src / "docs" / "docs.db", src / "docs" / "index" / "docs.db") if p.is_file())
    m1 = sqlite3.connect(f"file:{dbp}?immutable=1", uri=True)
    m1.row_factory = sqlite3.Row
    rows = m1.execute("SELECT * FROM documents").fetchall()
    facts = [json.loads(line) for line in (src / "facts.jsonl").read_text().splitlines() if line.strip()]
    if not dry:
        _client.set("memo0-migrate")
        for rel in pages:
            write_page(WIKI / rel, (src / "wiki" / rel).read_bytes())
        commit("migrate wiki from memory1", *pages)
        copy_docs(m1, rows, src / "docs" / "originals")
        import_facts(facts)
    print(json.dumps({"pages": len(pages), "docs": len(rows), "facts": len(facts)}))
