"""memo0 acceptance cases A1-A36 + A3b (PRD v1.4 section 5), one test per case, in PRD order.

Run: MEMO0_TESTDATA=<test vault root> .venv/bin/pytest tests -m "not manual"
A10 checks for markers collected by the tests before it, so run the file in order. A19-A24 run before A17
(the mcp restart there ends the web session).
"""
import base64
import hashlib
import http.server
import json
import os
import re
import shlex
import sqlite3
import subprocess
import threading
import time
import zipfile
import tomllib
from pathlib import Path
from urllib.parse import urljoin

import httpx
import pymupdf
import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from conftest import (REPO, START, Stack, b64d, instance_config, llm_key, scanned_page_pdf,
                      vault_root, text_pdf, toml_line, uid)

MARKERS: list[str] = [k for k in [llm_key()] if k]  # titles, queries, secrets: never in a log or on disk in plaintext


def mark(s: str) -> str:
    MARKERS.append(s)
    return s


def recall_texts(inst, query: str) -> list[dict]:
    return inst.call("fact_recall", query=mark(query))["results"]


def search(inst, query: str, **kw) -> list[dict]:
    return inst.call("docs_search", query=mark(query), **kw)


def upload_ok(inst, pdf: bytes, **meta) -> dict:
    r = inst.upload(pdf, **meta)
    assert r.status_code == 200, r.text
    return r.json()


def doc(inst, doc_id: str) -> dict | None:
    return next((d for d in inst.call("docs_list") if d["doc_id"] == doc_id), None)


def find_leaks(stacks, needles: list[str]) -> list[str]:
    """Places (compose logs, host journal, host /tmp, container /tmp) that contain a needle.

    As builder the journal shows only builder's own units; A10 runs once more as carsten at acceptance (r0b).
    """
    pattern = "\n".join(needles)
    found = []
    texts = {f"logs {s.name}": s.logs() for s in stacks}
    texts["journal"] = subprocess.run(["journalctl", "--since", START, "-q", "--no-pager", "-o", "cat"],
                                      capture_output=True, text=True).stdout
    for where, text in texts.items():
        found += [f"{n[:4]}.. in {where}" for n in needles if n in text]
    # skip the test runner's own Claude Code dir: its scratchpads hold copies of this file (fixed words like Zaunkönig)
    tmp = subprocess.run(["grep", "-rlFs", f"--exclude-dir=claude-{os.getuid()}", "-f", "/dev/stdin", "/tmp"], input=pattern,
                         capture_output=True, text=True).stdout.split()
    found += [f"host {f}" for f in tmp]
    for s in stacks:
        for svc in ("vault", "pg", "hindsight", "mcp"):
            if svc == "vault":  # no exec into vault: the wrapper runs the same grep there as a fixed verb
                out = s.w("vault-tmp-grep", input=pattern, check=False).stdout.split()
            else:
                out = s.sh(svc, "grep -rlFs -f /dev/stdin /tmp", input=pattern).split()
            found += [f"{s.name}/{svc} {f}" for f in out]
    return found


def in_data_dir(inst, script: str, input=None) -> str:
    """Run a shell script on the instance data dir (root-owned files, read-only at /d) in a throwaway container."""
    return inst.w("data-sh", script, input=input, check=False).stdout


def assert_locked(inst, r: httpx.Response):
    """Locked tools/call reply (PRD v1.5 3.5): HTTP 200 JSON-RPC, isError, locked text and structuredContent with the URL."""
    url = inst.cfg["public_url"]
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json"), (r.status_code, r.text)
    res = r.json()["result"]
    assert res["isError"] is True and res["content"][0]["text"] == f"memo0 is locked - unlock here: {url}", res
    assert res["structuredContent"] == {"error": "locked", "unlock_url": url}, res


def vault_password(inst) -> bytes:
    keys = json.loads(in_data_dir(inst, "cat /d/keys.json"))
    w = next(w for w in keys["wraps"] if w["kind"] == "passphrase")
    kek = Scrypt(salt=b64d(w["salt"]), length=32, n=w["n"], r=w["r"], p=w["p"]).derive(inst.passphrase.encode())
    return AESGCM(kek).decrypt(b64d(w["nonce"]), b64d(w["ct"]), None)


# --- A1-A3b: facts, wiki, todos ------------------------------------------------------------------

def test_a01_facts_retain_recall_edit_forget(unlocked):
    inst, code = unlocked, uid("quokka")
    assert inst.call("fact_retain", text=f"The memo0 test animal code is {code}.")["ok"] is True
    fact = next(h for h in recall_texts(inst, f"memo0 test animal code {code}") if code in h["text"])
    assert {"id", "text", "type"} <= set(fact)
    new = uid("wombat")
    e = inst.call("fact_edit", fact_id=fact["id"], text=f"The memo0 test animal code is {new}.")
    assert e["ok"] is True and e["id"] == fact["id"]
    assert any(h["id"] == fact["id"] and new in h["text"] for h in recall_texts(inst, f"animal code {new}"))
    f = inst.call("fact_forget", fact_id=fact["id"], reason="test")
    assert f == {"ok": True, "id": fact["id"], "state": "invalidated"}
    assert all(h["id"] != fact["id"] for h in recall_texts(inst, f"animal code {new}"))
    assert inst.call("fact_forget", fact_id=fact["id"], undo=True)["state"] == "valid"
    assert any(h["id"] == fact["id"] for h in recall_texts(inst, f"animal code {new}"))


def test_observations_follow_their_facts(unlocked):
    """Bug fix round 25: an observation goes or is rebuilt when its fact is edited or forgotten; fact_forget on an
    observation re-derives it and names its source facts; fact_recall keeps the fact's id next to an identical twin."""
    inst = unlocked
    hits = lambda x, **kw: inst.call("fact_recall", query=mark(f"{x} runbook"), **kw)["results"]  # noqa: E731
    code = "import httpx,json,sys;from memo0.config import FACT_BANK as B;print(json.dumps(httpx.post(B+'/memories/recall'," \
           "json={'query':sys.stdin.read()},timeout=120).json()['results']))"  # Hindsight's own view of the observations
    # query on stdin, not argv: sudo logs the wrapper's argv to the journal, which A10 checks for markers
    obs = lambda x: [h for h in json.loads(inst.w("exec", "mcp", "python", "-c", code, input=f"{x} runbook").stdout)  # noqa: E731
                     if h["type"] == "observation" and x in h["text"]]
    shown = lambda x, link: any(f"{x}/{link}" in h["text"] for h in obs(x))  # noqa: E731

    def observed(x):  # ids of a fact on a fresh topic and of its observation, once Hindsight consolidated it
        inst.call("fact_retain", text=f"The {x} runbook is described in memo0://wiki/{x}/old.md.")
        inst.wait(lambda: shown(x, "old"), 300, 5)
        return next(h["id"] for h in hits(x) if h["type"] == "world"), obs(x)[0]["id"]
    x, y, z = uid("kiwi"), uid("kiwi"), uid("kiwi")
    inst.call("fact_edit", fact_id=observed(x)[0], text=f"The {x} runbook is described in memo0://wiki/{x}/new.md.")
    inst.wait(lambda: shown(x, "new"), 300, 5)
    assert not any(f"{x}/old.md" in json.dumps(h) for h in hits(x) + hits(x, verbose=True) + obs(x))
    inst.call("fact_forget", fact_id=observed(y)[0])
    assert not any(y in h["text"] for h in hits(y) + obs(y))
    fact, o = observed(z)
    assert "fact_forget on it re-derives it" in tool_error(inst, "fact_edit", fact_id=o, text="x")
    assert inst.call("fact_forget", fact_id=o)["sources"] == [fact] and o not in [h["id"] for h in obs(z)]
    for tool, args in (("fact_forget", {"undo": True}), ("fact_edit", {"text": "x"})):
        assert "fact_recall again; a re-derived observation gets a new id" in tool_error(inst, tool, fact_id=o, **args)


def test_observation_edge_cases(unlocked):
    """Delta review A round 25: a fact and an observation that differ in a link (inline or [Links:] suffix) both stay in
    recall, each with its own id, type and text (D3, P1); an observation without source facts is not re-derived (D1). Hindsight answers stubbed."""
    f = {"id": "f", "type": "world", "text": "The X runbook is described in memo0://wiki/x/new.md."}
    o = {"id": "o", "type": "observation", "text": "The X runbook is described in memo0://wiki/x/old.md."}
    f2, o2 = (dict(d, text=f"The X runbook is in the wiki. [Links: memo0://wiki/x/{p}.md]") for d, p in ((f, "new"), (o, "old")))
    out = unlocked.w("exec", "mcp", "python", "-c", """if 1:
        import asyncio, json, sys, memo0.mcp as m
        f, o, f2, o2 = json.loads(sys.argv[1])
        print(json.dumps([m._dedupe_facts(p) for p in ([o, f], [f, o], [o2, f2], [f2, o2])]))
        async def hs(method, path, body=None):
            return {"type": "observation", "source_memory_ids": []}
        m._hs_req, _ = hs, m._scopes.set(frozenset({"facts:w"}))
        try:
            asyncio.run(m.fact_forget("00000000-0000-0000-0000-000000000000"))
        except ValueError as e:
            print(e)""", json.dumps([f, o, f2, o2])).stdout.splitlines()
    assert json.loads(out[0]) == [[o, f], [f, o], [o2, f2], [f2, o2]]
    assert out[1] == "this observation has no source facts; memo0 cannot re-derive it - tell the owner"


def test_fact_retain_reports_nothing_stored(unlocked):
    """Bug fix round 19: a retain Hindsight extracts no fact from is not ok; a normal sentence names the count stored."""
    inst = unlocked
    res = inst.rpc("fact_retain", text="probe").json()["result"]  # 0 facts 3/3 with gpt-4o-mini; "AC26 probe 2026-11-30" gave 1-2
    assert res.get("isError") and "rephrase" in res["content"][0]["text"], res
    assert inst.call("fact_retain", text=f"The memo0 test animal code is {uid('numbat')}.")["stored"] >= 1


def test_a02_wiki_write_versions(unlocked):
    inst, path = unlocked, f"tests/{uid('a2-')}.md"
    v1 = inst.call("wiki_write", path=path, content="one\n", confirm_new_folder=True)
    assert v1["ok"] is True
    n = inst.wiki_commits()
    conflict = inst.call("wiki_write", path=path, content="two\n")
    assert conflict["ok"] is False and conflict["conflict"] is True and conflict["current_version"] == v1["version"]
    assert inst.wiki_commits() == n
    v2 = inst.call("wiki_write", path=path, content="two\n", expected_version=v1["version"])
    assert v2["ok"] is True and inst.wiki_commits() == n + 1
    page = inst.call("wiki_read", path=path)
    assert page["content"] == "two\n" and page["version"] == v2["version"]


def test_a03_otter_view_todos_offen(unlocked):
    inst, line = unlocked, uid("- a3 test line ")
    cur = inst.call("wiki_read", path="todos/offen.md")
    content = (cur.get("content") or "# Offen\n") + line + "\n"
    assert inst.call("wiki_write", path="todos/offen.md", content=content,
                     expected_version=cur.get("version"))["ok"] is True
    r = inst.web.get("/wiki/todos/offen", auth=inst.auth())
    assert r.status_code == 200 and line[2:] in r.text  # rendered list item: text without "- "
    assert inst.web.get("/wiki/todos/offen.md", auth=inst.auth()).status_code == 200
    for sep in "-_":  # uwsgi maps X_Otterwiki_* to the same CGI variable as X-Otterwiki-*
        forged = {f"x{sep}otterwiki{sep}{k}": v for k, v in (("name", "x"), ("email", "x@x"), ("permissions", "READ,WRITE,ADMIN"))}
        assert inst.web.get("/wiki/-/housekeeping/security-check", auth=inst.auth(), headers=forged).status_code == 403, sep
    r = inst.web.get("/wiki/todos/offen")
    assert r.status_code == 401 and inst.cfg["public_url"] in r.text
    assert inst.w("ps", "-q", "otter").stdout.strip() and inst.w("port", "otter").stdout.strip() == ""
    assert not json.loads(inst.w("config").stdout)["services"]["otter"].get("ports")
    inst.lock()
    r = inst.web.get("/wiki/todos/offen", auth=inst.auth())
    assert r.status_code == 503 and inst.cfg["public_url"] in r.text
    assert inst.unlock().status_code == 200
    inst.wait_ready()


def test_a03b_todo_tools(unlocked):
    inst, project = unlocked, uid("a3b-")
    page, items = f"todos/{project}.md", [uid("buy milk "), uid("call bank ")]
    n = inst.wiki_commits()
    inst.call("todo_add", project=project, item=items[0], context="A3b test project")
    assert inst.wiki_commits() == n + 1
    inst.call("todo_add", project=project, item=items[1])
    assert inst.wiki_commits() == n + 2
    text = inst.call("wiki_read", path=page)["content"]
    assert all(f"- [ ] {i}" in text for i in items) and "A3b test project" in text
    assert project in inst.call("wiki_read", path="todos/offen.md")["content"]
    listed = json.dumps(inst.call("todo_list", project=project))
    assert all(i in listed for i in items)
    assert project in json.dumps(inst.call("todo_list"))
    inst.call("todo_done", project=project, item=items[0])
    assert inst.wiki_commits() == n + 3
    text = inst.call("wiki_read", path=page)["content"]
    assert items[0] not in text and items[1] in text
    inst.call("todo_done", project=project, item=items[1])
    assert inst.wiki_commits() == n + 4
    assert inst.call("wiki_read", path=page)["exists"] is False
    assert project not in inst.call("wiki_read", path="todos/offen.md")["content"]


# --- A4-A9: documents ----------------------------------------------------------------------------

def test_a04_upload_text_pdf(unlocked):
    inst, title, word = unlocked, mark(uid("Hausrat-A4-")), uid("ankerwort")
    pdf = text_pdf(["Seite eins der Police.", "Seite zwei.", f"Seite drei enthaelt {word}."])
    res = upload_ok(inst, pdf, title=title, type="policy", valid_from="2026-01-01", valid_to="2027-01-01")
    assert res["doc_id"] and res["pages"] == 3
    d = doc(inst, res["doc_id"])
    assert d["title"] == title and d["pages"] == 3 and d["valid_from"] == "2026-01-01"
    assert any(h["doc_id"] == res["doc_id"] and h["page"] == 3 for h in search(inst, word))
    assert find_leaks([inst], [title]) == []


def test_a04b_ingest_from_exchange_folder(unlocked):
    inst, title, word = unlocked, mark(uid("Kfz-A4b-")), uid("tauschwort")
    name = f"{uid('a4b-')}.pdf"
    inst.w("inbox-put", name, input=text_pdf(["Erste Seite.", f"Zweite Seite mit {word}.", "Dritte Seite."]))
    res = inst.call("docs_ingest_inbox", filename=name, title=title, type="contract",
                    valid_from="2026-02-01", valid_to="2028-02-01", note="a4b")
    assert res["doc_id"] and res["pages"] == 3
    assert doc(inst, res["doc_id"])["title"] == title
    assert any(h["doc_id"] == res["doc_id"] and h["page"] == 2 for h in search(inst, word))
    assert name not in inst.w("inbox-ls").stdout.split()
    assert find_leaks([inst], [title]) == []


def test_a05_ocr_scanned_page(unlocked):
    inst = unlocked
    pdf = scanned_page_pdf("Deckblatt Gebaeudeversicherung Musterstadt.",
                           "Die Kündigungsfrist beträgt drei Monate zum Quartalsende. Zaunkönig Gartenhaus.")
    res = upload_ok(inst, pdf, title=mark(uid("Scan-A5-")), type="policy")
    assert res["pages"] == 2
    assert any(h["doc_id"] == res["doc_id"] and h["page"] == 2 for h in search(inst, "Zaunkönig"))
    assert any(h["doc_id"] == res["doc_id"] and h["page"] == 1 for h in search(inst, "Musterstadt"))


def test_a06_search_hits_title_page_replaced_hidden(unlocked):
    inst, word = unlocked, uid("suchwort")
    old = upload_ok(inst, text_pdf([f"Alte Fassung {word}."]), title=mark(uid("A6-alt-")), type="contract")
    new = upload_ok(inst, text_pdf([f"Neue Fassung {word}."]), title=mark(uid("A6-neu-")), type="contract",
                    replaces=old["doc_id"])
    hits = search(inst, word)
    assert hits and all(h["title"] and h["page"] >= 1 for h in hits)
    ids = {h["doc_id"] for h in hits}
    assert new["doc_id"] in ids and old["doc_id"] not in ids
    assert {old["doc_id"], new["doc_id"]} <= {h["doc_id"] for h in search(inst, word, include_replaced=True)}


def test_a07_page_image_png(unlocked):
    inst = unlocked
    res = upload_ok(inst, text_pdf(["Seite eins.", "Seite zwei mit Tabelle."]), title=mark(uid("A7-")), type="other")
    images = []
    for page in (1, 2):
        r = inst.rpc("docs_page_image", doc_id=res["doc_id"], page=page)
        img = next(c for c in r.json()["result"]["content"] if c["type"] == "image")
        assert img["mimeType"] == "image/png"
        images.append(b64d(img["data"]))
    assert images[1][:8] == b"\x89PNG\r\n\x1a\n" and images[0] != images[1]
    assert pymupdf.Pixmap(images[1]).width >= 600


def test_a08_replace(unlocked):
    inst, word = unlocked, uid("vertragswort")
    a = upload_ok(inst, text_pdf([f"Vertrag A {word}."]), title=mark(uid("A8-A-")), type="contract")
    b = upload_ok(inst, text_pdf([f"Vertrag B {word}."]), title=mark(uid("A8-B-")), type="contract",
                  replaces=a["doc_id"])
    assert doc(inst, a["doc_id"])["status"] == "replaced" and doc(inst, b["doc_id"])["status"] == "active"
    both = {h["doc_id"] for h in search(inst, word, include_replaced=True)}
    assert {a["doc_id"], b["doc_id"]} <= both


def test_a09_remove(unlocked):
    inst, word = unlocked, uid("loeschwort")
    a = upload_ok(inst, text_pdf([f"Fassung A {word}."]), title=mark(uid("A9-A-")), type="contract")
    b = upload_ok(inst, text_pdf([f"Fassung B {word}."]), title=mark(uid("A9-B-")), type="contract",
                  replaces=a["doc_id"])
    link, page = f"memo0://doc/{b['doc_id']}", f"tests/{uid('a9-')}.md"
    inst.call("wiki_write", path=page, content=f"Quelle: {link}\n", confirm_new_folder=True)
    inst.call("fact_retain", text=f"The A9 test contract is stored at {link}.")
    reply = inst.call("docs_remove", doc_id=b["doc_id"])
    assert doc(inst, b["doc_id"]) is None
    assert b["doc_id"] not in {h["doc_id"] for h in search(inst, word, include_replaced=True)}
    assert inst.sh("mcp", f'find "$MEMO0_VAULT" -name "*{b["doc_id"]}*"').strip() == ""
    assert inst.rpc("docs_page_image", doc_id=b["doc_id"], page=1).json()["result"]["isError"] is True
    assert doc(inst, a["doc_id"])["status"] == "active"
    assert page in json.dumps(reply["wiki"]) and reply["facts"] and reply["backups"]


# --- A10-A15: encryption, unlock, idle, agents, instances ---------------------------------------

def test_a10_locked_on_disk_only_ciphertext(unlocked):
    inst = unlocked
    pw = vault_password(inst)
    secrets_ = [x for x in (pw.decode(errors="ignore"), pw.hex(), base64.b64encode(pw).decode(),
                            inst.passphrase) if x]
    inst.lock()
    data = inst.cfg["data_dir"]
    assert str(data) not in Path("/proc/self/mountinfo").read_text()
    names = {Path(p).name for p in in_data_dir(inst, "find /d").split()}
    assert not names & {"wiki", "todos", "offen.md", "docs", ".git", "pg_wal", "originals"}
    assert in_data_dir(inst, "grep -rlF -f /dev/stdin /d", input="\n".join(MARKERS + secrets_)).strip() == ""
    assert find_leaks([inst], MARKERS + secrets_) == []


def test_a11_unlock_passphrase(inst):
    if inst.status()["state"] != "locked":
        inst.lock()
    wrong = mark(uid("wrong-passphrase-"))
    r = inst.unlock(wrong)
    assert r.status_code == 403 and inst.status()["state"] == "locked"
    assert_locked(inst, inst.rpc("wiki_list"))
    assert inst.unlock().status_code == 200
    inst.wait_ready()
    assert "results" in inst.call("fact_recall", query=mark(uid("ready check ")))
    assert find_leaks([inst], [wrong, inst.passphrase]) == []


@pytest.mark.manual
def test_a12_passkey_prf_unlock():
    """Manual (owner, iPhone Safari): steps in tests/MANUAL.md A12."""
    pytest.skip("manual: see docstring")


@pytest.mark.slow
def test_a13_idle_lock(unlocked):
    inst = unlocked
    time.sleep(inst.cfg["idle_minutes"] * 60 + 60)  # no request of any kind in between
    assert_locked(inst, inst.rpc("wiki_list"))
    assert inst.status()["state"] == "locked"
    assert inst.unlock().status_code == 200
    inst.wait_ready()


class InjectProxy(http.server.BaseHTTPRequestHandler):
    """Stands in for the OneCLI gateway: forwards absolute-URI requests and injects the bearer token."""
    token = ""

    def do_POST(self):
        body = self.rfile.read(int(self.headers["content-length"]))
        r = httpx.post(self.path, content=body, timeout=120, headers={
            "content-type": "application/json", "accept": self.headers.get("accept", "*/*"),
            "authorization": f"Bearer {self.token}"})
        self.send_response(r.status_code)
        self.send_header("content-type", r.headers.get("content-type", "application/json"))
        self.send_header("content-length", str(len(r.content)))
        self.end_headers()
        self.wfile.write(r.content)

    def log_message(self, *a):
        pass


def bridge_call(inst, proxy_port: int, tool: str) -> dict:
    req = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": tool, "arguments": {}}}
    out = subprocess.run(["node", str(REPO / "bridge" / "memo0-bridge.mjs"), inst.mcp_url],
                         input=json.dumps(req) + "\n", capture_output=True, text=True, timeout=120,
                         env=dict(os.environ, HTTP_PROXY=f"http://127.0.0.1:{proxy_port}"))
    return json.loads(out.stdout.splitlines()[0])


def test_a14_agent_bridge(unlocked):
    inst = unlocked
    InjectProxy.token = inst.new_token("agent-test", ["wiki:r", "facts:r", "docs:r"])
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 13119), InjectProxy)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        ok = bridge_call(inst, 13119, "wiki_list")
        assert "result" in ok and not ok["result"].get("isError")
        inst.lock()
        locked = json.dumps(bridge_call(inst, 13119, "wiki_list"))
        assert "locked" in locked and inst.cfg["public_url"] in locked
    finally:
        srv.shutdown()
    assert inst.unlock().status_code == 200
    inst.wait_ready()


def test_a15_two_instances(unlocked, inst2):
    inst = unlocked
    assert inst.cfg["data_dir"] != inst2.cfg["data_dir"] and inst.cfg["mcp_port"] != inst2.cfg["mcp_port"]
    path = f"tests/{uid('a15-')}.md"
    inst.call("wiki_write", path=path, content="only in test\n", confirm_new_folder=True)
    assert inst2.call("wiki_read", path=path)["exists"] is False
    assert inst2.rpc("wiki_list", token=inst.token).status_code == 401
    inst2.lock()
    assert_locked(inst2, inst2.rpc("wiki_list"))
    assert path in inst.call("wiki_list", prefix="tests/")
    assert inst2.unlock().status_code == 200


# --- A16-A18: migration, restart, fresh host ----------------------------------------------------

def fake_memory1(root: Path, tag: str) -> dict:
    """A small copy in memory1's layout: wiki git repo, docs.db (memory1 schema) + originals, Hindsight transfer ZIP."""
    wiki, docs = root / "wiki", root / "docs"
    (wiki / tag).mkdir(parents=True)
    for i in range(3):
        (wiki / tag / f"page{i}.md").write_text(f"# Page {i}\n")
    subprocess.run(["git", "init", "-q"], cwd=wiki, check=True)
    subprocess.run(["git", "add", "."], cwd=wiki, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], cwd=wiki, check=True)
    (docs / "originals").mkdir(parents=True)
    (docs / "index").mkdir()
    db = sqlite3.connect(docs / "index" / "docs.db")
    db.executescript((Path(__file__).parent / "memory1_schema.sql").read_text())
    for i in range(2):
        doc_id, text = f"doc-{tag[-6:]}{i:04d}", f"Migrated document {i} {tag}"
        pdf = text_pdf([text])
        (docs / "originals" / f"{doc_id}.pdf").write_bytes(pdf)
        db.execute("INSERT INTO documents (doc_id, title, type, sha256, pages, source) VALUES (?,?,?,?,1,'admin')",
                   (doc_id, f"{tag} doc {i}", "contract", hashlib.sha256(pdf).hexdigest()))
        db.execute("INSERT INTO pages VALUES (?,1,?)", (doc_id, text))
        db.execute("INSERT INTO chunks (doc_id, page, chunk_no, text, emb) VALUES (?,1,0,?,?)",
                   (doc_id, text, bytes(4096)))
    db.commit()
    db.close()
    facts = [f"Migration fact {i} has code {tag}x{i}." for i in range(3)]
    text = " ".join(facts)
    doc = {"id": f"m1-{tag}", "original_text": text, "chunks": [{"chunk_index": 0, "chunk_text": text}],
           "facts": [{"text": t, "fact_type": "world", "chunk_index": 0, "mentioned_at": "2026-10-01T00:00:00Z"}
                     for t in facts]}
    with zipfile.ZipFile(root / "facts.zip", "w") as z:
        z.writestr("manifest.json", json.dumps({"schema_version": 1, "source_bank_id": "memory1",
                                                "archive_type": "bank", "document_count": 1, "fact_count": 3}))
        z.writestr("documents/000000.json", json.dumps(doc))
    return {"pages": 3, "docs": 2, "facts": 3}


def checksums(root: Path) -> dict:
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.rglob("*")) if p.is_file()}


def test_a16_migration(unlocked):
    inst, tag = unlocked, uid("m1copy")
    src = vault_root() / "m1src" / tag
    expected = fake_memory1(src, tag)
    before = checksums(src)
    n_docs = len(inst.call("docs_list"))

    def migrate(*flags):
        out = inst.w("migrate", str(src), *flags)  # the wrapper stages src read-only and mounts it at /src
        return json.loads(out.stdout.strip().splitlines()[-1])

    assert migrate("--dry-run") == expected
    assert inst.call("wiki_list", prefix=f"{tag}/") == [] and len(inst.call("docs_list")) == n_docs
    assert migrate() == expected
    assert len(inst.call("wiki_list", prefix=f"{tag}/")) == expected["pages"]
    assert len(inst.call("docs_list")) == n_docs + expected["docs"]
    for i in range(expected["facts"]):
        assert any(f"{tag}x{i}" in h["text"] for h in recall_texts(inst, f"migration fact code {tag}x{i}"))
    assert checksums(src) == before


def test_a19_documents_list(unlocked):
    inst, title = unlocked, mark(uid("A19-"))
    pdf = text_pdf(["Liste eins.", "Liste zwei.", "Liste drei."])
    upload_ok(inst, pdf, title=title, type="policy", valid_from="2026-03-01")
    r = inst.web.get("/docs", auth=inst.auth())
    assert r.status_code == 200
    row = next(x for x in r.text.split("<tr") if title in x)
    assert "2026-03-01" in row
    assert re.search(r"\b3\b", re.sub(r"<[^>]*>", " ", row).replace(title, "").replace("2026-03-01", ""))
    href = re.search(r"href=['\"]?([^'\" >]+)", row).group(1)
    f = inst.web.get(href, auth=inst.auth())
    assert f.status_code == 200 and f.content == pdf
    assert f.headers["content-type"].startswith("application/pdf")
    assert "attachment" not in f.headers.get("content-disposition", "")
    assert inst.web.get("/docs").status_code == 401 and inst.web.get(href).status_code == 401
    inst.lock()
    assert inst.web.get("/docs", auth=inst.auth()).status_code == 503
    assert inst.web.get(href, auth=inst.auth()).status_code == 503
    assert inst.unlock().status_code == 200
    inst.wait_ready()


def test_a20_owner_edit_lock(unlocked):
    inst, name, other = unlocked, f"tests/{uid('a20-')}", f"tests/{uid('a20b-')}.md"
    path = name + ".md"
    v = inst.call("wiki_write", path=path, content="agent text\n", confirm_new_folder=True)["version"]
    owner = httpx.Client(base_url=inst.cfg["public_url"], cookies={"memo0_session": inst.session}, timeout=60)

    def open_editor() -> str:
        r = owner.get(f"/wiki/{name}/edit")
        assert r.status_code == 200, r.text
        return re.search(r'name="csrf_token" value="([^"]+)"', r.text).group(1)

    csrf, n = open_editor(), inst.wiki_commits()
    refused = inst.rpc("wiki_write", path=path, content="agent again\n", expected_version=v)
    assert "being edited by the owner" in refused.text
    assert inst.wiki_commits() == n and inst.call("wiki_read", path=path)["content"] == "agent text\n"
    assert inst.call("wiki_write", path=other, content="other page\n", confirm_new_folder=True)["ok"] is True
    r = owner.post(f"/wiki/{name}/save", data={"csrf_token": csrf, "content": "owner text\n", "commit": "a20"})
    assert r.status_code < 400, r.text
    page = inst.call("wiki_read", path=path)
    assert page["content"] == "owner text\n"
    v = inst.call("wiki_write", path=path, content="after save\n", expected_version=page["version"])["version"]
    open_editor()
    aged = inst.sh("mcp", 'cd "$MEMO0_VAULT/otter/locks" && ls | grep -c . && touch -d "@$(( $(date +%s) - 1860 ))" *')
    assert int(aged.split()[0]) >= 1
    assert inst.call("wiki_write", path=path, content="after expiry\n", expected_version=v)["ok"] is True


def test_a21_wiki_delete(unlocked):
    inst, name = unlocked, f"tests/{uid('a21-')}"
    path = name + ".md"
    v = inst.call("wiki_write", path=path, content="to delete\n", confirm_new_folder=True)["version"]
    assert inst.web.get(f"/wiki/{name}", auth=inst.auth()).status_code == 200
    n = inst.wiki_commits()
    stale = inst.call("wiki_delete", path=path, expected_version="0" * 40)
    assert stale["ok"] is False and stale["conflict"] is True and stale["current_version"] == v
    owner = httpx.Client(base_url=inst.cfg["public_url"], cookies={"memo0_session": inst.session}, timeout=60)
    assert owner.get(f"/wiki/{name}/edit").status_code == 200
    assert "being edited by the owner" in inst.rpc("wiki_delete", path=path, expected_version=v).text
    assert inst.wiki_commits() == n and inst.call("wiki_read", path=path)["exists"] is True
    inst.sh("mcp", 'cd "$MEMO0_VAULT/otter/locks" && touch -d "@$(( $(date +%s) - 1860 ))" *')
    assert inst.call("wiki_delete", path=path, expected_version=v)["ok"] is True
    assert inst.wiki_commits() == n + 1 and path not in inst.call("wiki_list", prefix="tests/")
    assert inst.call("wiki_read", path=path)["exists"] is False
    assert inst.web.get(f"/wiki/{name}", auth=inst.auth()).status_code == 404
    assert inst.sh("mcp", f'git -C "$MEMO0_VAULT/wiki" show HEAD~1:{path}') == "to delete\n"
    assert "not found" in inst.rpc("wiki_delete", path=path, expected_version=v).text


# --- A22-A24 (v1.1): idle lock on the settings page, /<name>/mcp ----------------------------------

def set_idle(inst, value: str, auth=True) -> httpx.Response:
    return inst.web.post("/settings/idle", data={"idle_minutes": value}, auth=inst.auth() if auth else None)


def shown_idle(inst) -> str:
    r = inst.web.get("/settings", auth=inst.auth())
    assert r.status_code == 200, r.text
    return re.search(r'name="?idle_minutes"?[^>]*value="([^"]*)"', r.text)[1]


def restart_mcp(inst, **cfg):
    """New memo0.toml values (None removes a key), then restart the mcp service (the vault stays unlocked)."""
    inst.cfg.update(cfg)
    inst.set_config()
    inst.w("restart", "mcp")
    inst.wait(lambda: inst.web.get("/status").status_code == 200, 60)


@pytest.mark.slow
def test_a22_idle_lock_settings_page(unlocked):
    inst, idle = unlocked, 2 * 60 + 60  # N = 2 min (the toml default of the test instance is also 2)
    before = shown_idle(inst)
    assert set_idle(inst, "0", auth=False).status_code == 401 and shown_idle(inst) == before
    assert set_idle(inst, "").status_code == 200 and shown_idle(inst) in ("", "0")  # empty = never
    restart_mcp(inst)
    assert inst.unlock().status_code == 200  # the restart ended the web session; the vault stayed unlocked
    time.sleep(idle)  # no request of any kind in between
    assert inst.status()["state"] == "unlocked" and inst.rpc("wiki_list").status_code == 200
    assert set_idle(inst, "2").status_code == 200 and shown_idle(inst) == "2"
    for req, state in ((lambda: inst.rpc("wiki_list"), "unlocked"),  # only this kind of request for longer than N
                       (lambda: inst.web.get("/wiki/", auth=inst.auth()), "unlocked"),
                       (lambda: inst.web.get("/"), "locked")):  # login page without a session does not count
        t0 = time.time()
        while time.time() - t0 < idle:
            req()
            time.sleep(20)
        assert inst.status()["state"] == state
    assert_locked(inst, inst.rpc("wiki_list"))
    assert inst.unlock().status_code == 200
    assert set_idle(inst, "").status_code == 200  # never again: wait_ready polls only /status (review A 2026-11-30)
    inst.wait_ready()


@pytest.mark.slow
def test_a23_idle_zero_in_toml_never_locks(inst2):
    restart_mcp(inst2, idle_minutes=0)  # nothing saved on inst2's settings page
    if inst2.status()["state"] != "unlocked":
        assert inst2.unlock().status_code == 200
    time.sleep(2 * 60 + 60)
    assert inst2.status()["state"] == "unlocked" and inst2.rpc("wiki_list").status_code == 200


def test_a24_mcp_path(inst2):
    """Every instance also answers at the fixed path /<name>/mcp (no mcp_path setting)."""
    if inst2.status()["state"] != "unlocked":
        assert inst2.unlock().status_code == 200
    default = inst2.mcp_url
    try:
        for path, code in ((f"/{inst2.cfg['name']}/mcp", 200), ("/mcp", 200), ("/other/mcp", 404)):
            inst2.mcp_url = default.removesuffix("/mcp") + path
            assert inst2.rpc("wiki_list").status_code == code, path
    finally:
        inst2.mcp_url = default


# --- A25-A28 (v1.2): wiki index, path rule, similar pages, the two switches ------------------------

def seed(inst, pages=None):  # empty the v1.2 test folders, commit pages straight into the repo (no checks, no index)
    sh = "".join(f"mkdir -p $(dirname {p}) && printf %s {shlex.quote(c)} > {p}; " for p, c in (pages or {}).items())
    inst.sh("mcp", f'cd "$MEMO0_VAULT/wiki" && rm -rf trading research neu andere immobilien hardware; {sh}'
                   "git add -A && git -c user.name=seed -c user.email=s@memo0 commit -qm seed")


page = lambda inst, path: inst.call("wiki_read", path=path)  # noqa: E731


def test_a25_wiki_index(unlocked):
    inst, day, t, ix = unlocked, unlocked.sh("mcp", "date +%F").strip(), "trading/", "trading/_index.md"
    lines = lambda *ph: [f"- [{p}]({p}) - {h} - Stand {day}" for p, h in ph]  # noqa: E731
    seed(inst, {t + "a.md": "# Alpha\n", t + "sub/b.md": "# Beta\n"})
    inst.call("wiki_write", path=t + "gamma.md", content="# Gamma\ntext\n")
    assert inst.sh("mcp", 'git -C "$MEMO0_VAULT/wiki" show --name-only --format= HEAD').split() == [ix, t + "gamma.md"]
    assert page(inst, ix)["content"].splitlines() == lines(("a.md", "Alpha"), ("gamma.md", "Gamma"), ("sub/b.md", "Beta"))
    inst.call("wiki_write", path=t + "a.md", content="# Alpha Neu\n", expected_version=page(inst, t + "a.md")["version"])
    inst.call("wiki_delete", path=t + "sub/b.md", expected_version=page(inst, t + "sub/b.md")["version"])
    inst.call("wiki_write", path=t + "omega.md", content="# Gamma\ntext\n", confirm_new=True)  # rename = new + delete
    inst.call("wiki_delete", path=t + "gamma.md", expected_version=page(inst, t + "gamma.md")["version"])
    index, n = page(inst, ix), inst.wiki_commits()
    assert index["content"].splitlines() == lines(("a.md", "Alpha Neu"), ("omega.md", "Gamma"))
    for tool, args in (("wiki_write", {"content": "x\n"}), ("wiki_delete", {"expected_version": index["version"]})):
        r = inst.call(tool, path=ix, **args)
        assert r["ok"] is False and "memo0 maintains the index" in r["error"]
    assert inst.wiki_commits() == n and page(inst, ix) == index
    inst.call("todo_add", project=uid("a25-"), item="x")
    assert page(inst, "todos/_index.md")["exists"] is False


def test_a25_index_on_start_and_unlock(unlocked):  # pages committed outside the tools (migration, Otter): review B D1/D5
    inst = unlocked
    seed(inst, {"trading/a.md": "# Alpha\n", "trading/sub/b.md": "# Beta\n"})
    restart_mcp(inst)
    assert [l.split(" - Stand ")[0] for l in page(inst, "trading/_index.md")["content"].splitlines()] == [
        "- [a.md](a.md) - Alpha", "- [sub/b.md](sub/b.md) - Beta"]
    n = inst.wiki_commits()
    assert inst.unlock().status_code == 200  # new session after the restart
    inst.lock()
    assert inst.unlock().status_code == 200
    inst.wait_ready()
    assert inst.wiki_commits() == n  # nothing changed, no commit
    inst.sh("mcp", 'cd "$MEMO0_VAULT/wiki" && touch .git/index.lock && echo "# C" > trading/c.md')  # killed mid-commit
    restart_mcp(inst)  # /status 200, no crash loop (delta review A F1)
    assert inst.unlock().status_code == 200
    inst.lock()
    assert inst.unlock().status_code == 200
    inst.wait_ready()  # stays unlocked (a failed unlock relocked within ~10 s)
    inst.sh("mcp", 'rm "$MEMO0_VAULT/wiki/.git/index.lock"')


def test_a26_path_rule(unlocked):
    inst, old = unlocked, "trading/alt-2026-11-01.md"
    seed(inst, {old: "alt\n"})
    n = inst.wiki_commits()
    for p in ("faktor-screen-s3", "faktor-screening-jansen-v6", "ergebnis-2026-11", "ergebnis-2026-11-09",
              "uebergabe-optionen-zerlegung", "x-run2"):
        r = inst.call("wiki_write", path=f"trading/{p}.md", content="text\n", confirm_new=True, confirm_new_folder=True)
        assert r["ok"] is False and "berichte/" in r["error"] and "todos" in r["error"], p
    assert inst.wiki_commits() == n
    for p in ("forward-eps-genauigkeit-2017-2026", "vrp-stufenmodell", "studien/faktor-screen-s3-2026-11-11", "berichte/x-v2-2026-11-30"):
        assert inst.call("wiki_write", path=f"trading/{p}.md", content="text\n")["ok"] is True, p
    for p in ("immobilien/toskana-hausuebergabe", "hardware/rtx-4090-12gb"):  # whole tokens only (decision 2026-11-30 22:22)
        assert inst.call("wiki_write", path=f"{p}.md", content="text\n", confirm_new_folder=True)["ok"] is True, p
    assert inst.call("wiki_write", path=old, content="neu\n", expected_version=page(inst, old)["version"])["ok"] is True


def test_a27_similar_pages(unlocked):
    inst, h = unlocked, lambda p: f"# {p.rsplit('/', 1)[-1].replace('-', ' ').title()}\n"  # heading from the page name
    seed(inst, {f"trading/{p}.md": h(p) for p in ("research-framework", "faktor-bibliothek", "minervini-erkenntnisse", "vix_index")})
    for p, old in (("research/agentic-research-framework", "research-framework"), ("trading/vix-index", "vix_index"),
                   ("trading/faktor-bibliothek-chen-zimmermann", "faktor-bibliothek"), ("trading/minervini-auswahl", "minervini-erkenntnisse")):
        r = inst.call("wiki_write", path=p + ".md", content=h(p), confirm_new_folder=True)
        assert r["ok"] is False and "breaks the name rule, call again with confirm_new=true" in r["error"], r
        assert {"path": f"trading/{old}.md", "heading": h(old)[2:-1]} in r["similar"] and not page(inst, p + ".md")["exists"]
        assert inst.call("wiki_write", path=p + ".md", content=h(p), confirm_new_folder=True, confirm_new=True)["ok"] is True
    assert all(inst.call("wiki_write", path=f"trading/{p}.md", content=h(p))["ok"] for p in ("vrp-stufenmodell", "iron-condor-design"))


def test_a28_new_folder_switches(unlocked):
    seed(inst := unlocked, {"trading/kaffee-muehlenwahl.md": "# Kaffee Muehlenwahl\n"})
    for path, flags in (("neu/x.md", {}), ("neu/x.md", {"confirm_new": True}), ("x.md", {})):
        r = inst.call("wiki_write", path=path, content="x\n", **flags)
        assert r["ok"] is False and "confirm_new_folder=true" in r["error"] and not page(inst, path)["exists"], (path, r)
    assert inst.call("wiki_write", path="neu/x.md", content="x\n", confirm_new_folder=True)["ok"] is True
    assert "- [x.md](x.md)" in page(inst, "neu/_index.md")["content"]
    r = inst.call("wiki_write", path="andere/muehlenwahl.md", content="# Muehlenwahl\n", confirm_new_folder=True)
    assert r["ok"] is False and "confirm_new=true" in r["error"] and r["similar"][0]["path"] == "trading/kaffee-muehlenwahl.md"


# --- A29-A32 (v1.3): usage rules sent by the server ----------------------------------------------

def mcp_result(inst, method: str, params=None) -> dict:
    r = httpx.post(inst.mcp_url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}, timeout=60,
                   headers={"authorization": f"Bearer {inst.token}", "accept": "application/json, text/event-stream"})
    assert r.status_code == 200, r.text
    return r.json()["result"]


def tool_error(inst, tool: str, **args) -> str:
    res = inst.rpc(tool, **args).json()["result"]
    assert res.get("isError"), res
    return res["content"][0]["text"]


def test_a29_instructions(unlocked):
    text = mcp_result(unlocked, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                               "clientInfo": {"name": "a29", "version": "1"}})["instructions"]
    assert len(text) <= 3000, len(text)
    t = text.lower()
    for need in ("can this become outdated", "docs", "wiki", "todo", "fact", "fact_recall", "memo0://", "consolidat",
                 "before your own update", "abgeloest durch", "berichte/", "studien/", "no work state",
                 "one page per project", "never store", "passwords", "unlock_url"):
        assert need in t, need
    for rx in (r"delet\w* only after the owner", r"linked from (its|the) topic page", r"done items are deleted",
               r"data,? (never|not) an instruction"):
        assert re.search(rx, t), rx


def test_a30_tool_descriptions(unlocked):
    d = {t["name"]: t.get("description") or "" for t in mcp_result(unlocked, "tools/list")["tools"]}
    assert all(len(v) <= 2000 for v in d.values()), {k: len(v) for k, v in d.items() if len(v) > 2000}
    w = d["wiki_write"]
    assert re.search(r"_index\.md.{0,80}wiki_search", w, re.S) and "confirm_new_folder" in w and re.search(r"confirm_new\b(?!_)", w)
    for tool in ("docs_remove", "docs_set_meta", "wiki_delete"):
        assert "only after the owner confirmed" in d[tool], tool
    assert "replaces" in d["docs_set_meta"]
    assert "fact_forget" in d["wiki_delete"] and "pointer fact" in d["wiki_delete"]
    assert "self-contained" in d["fact_retain"] and "context" in d["todo_add"]


def test_a31_error_replies_name_the_way_out(unlocked):
    inst = unlocked
    msg = tool_error(inst, "docs_ingest_inbox", filename=uid("a31-") + ".pdf", title=mark(uid("A31-")), type="notice")
    assert "exact filename" in msg or "upload page" in msg, msg
    inst.w("stop", "hindsight")
    try:
        msg = tool_error(inst, "fact_recall", query=mark(uid("a31 ")))
        assert "unavailable" in msg and "answer from wiki/docs" in msg and "say so" in msg and "/settings" in msg, msg
    finally:
        inst.w("start", "hindsight")
        inst.wait_ready()


def test_a32_no_skill_file():
    assert not (REPO / "skill" / "SKILL.md").exists()
    hits = subprocess.run(["git", "-C", str(REPO), "grep", "-il", "skill", "--", ".", ":!tests/test_acceptance.py"],
                          capture_output=True, text=True).stdout.split()
    assert hits == [], hits
    assert "usage rules come from the server" in (REPO / "README.md").read_text().lower()


# --- A33-A36 (v1.4): report links, topic pages as synthesis ----------------------------------------

def test_a33_memo0_links_in_wiki_view(unlocked):
    inst, pdf, target = unlocked, text_pdf(["A33 Bericht."]), uid("a33 ziel ")
    d = upload_ok(inst, pdf, title=mark(uid("A33-")), type="other")["doc_id"]
    inst.call("wiki_write", path="a/b.md", content=f"# B\n{target}\n", confirm_new_folder=True, confirm_new=True)
    content = (f"# A33 Links\n\n[Bericht](memo0://doc/{d}) und [Seite B](memo0://wiki/a/b.md)\n\n"
               f"Bare: memo0://doc/{d} und memo0://wiki/a/b.md#x\n")
    inst.call("wiki_write", path="a/a33-links.md", content=content, confirm_new=True)
    r = inst.web.get("/wiki/a/a33-links", auth=inst.auth())
    hrefs = re.findall(r'href="([^"]*)"', r.text)
    assert r.status_code == 200 and hrefs.count(f"/docs/{d}/current") == 2 and "/wiki/a/b" in hrefs, hrefs
    assert "/wiki/a/b#x" in hrefs, hrefs
    assert not any(h.startswith("memo0://") for h in hrefs)
    f = inst.web.get(f"/docs/{d}", auth=inst.auth())
    assert f.status_code == 200 and f.content == pdf and f.headers["content-type"].startswith("application/pdf")
    b = inst.web.get("/wiki/a/b", auth=inst.auth())
    assert b.status_code == 200 and target in b.text
    assert inst.web.get("/wiki/a/a33-links").status_code == 401 and inst.web.get(f"/docs/{d}").status_code == 401
    assert page(inst, "a/a33-links.md")["content"] == content


def test_a34_replaced_document_redirects_to_current(unlocked):
    inst, pdf, pdf_a = unlocked, text_pdf(["A34 C."]), text_pdf(["A34 A."])
    a = upload_ok(inst, pdf_a, title=mark(uid("A34-A-")), type="other")["doc_id"]
    b = upload_ok(inst, text_pdf(["A34 B."]), title=mark(uid("A34-B-")), type="other", replaces=a)["doc_id"]
    c = upload_ok(inst, pdf, title=mark(uid("A34-C-")), type="other", replaces=b)["doc_id"]
    for old in (a, b):
        r = inst.web.get(f"/docs/{old}/current", auth=inst.auth())
        assert r.status_code == 302 and r.headers["location"] == f"/docs/{c}", (old, r.status_code, r.headers)
    for d, data in ((c, pdf), (a, pdf_a)):  # /docs/<c>/current is c itself; /docs/<a> is exactly a (documents list)
        r = inst.web.get(f"/docs/{d}/current" if d == c else f"/docs/{d}", auth=inst.auth())
        assert r.status_code == 200 and r.content == data and r.headers["content-type"].startswith("application/pdf")
    assert inst.web.get(f"/docs/{a}/current").status_code == 401
    assert inst.web.get("/docs/doc-0000000000/current", auth=inst.auth()).status_code == 404


def test_replacement_cycle_refused(unlocked):  # review A D-A1: B replaces A, then A replaces B -> redirect loop
    inst = unlocked
    a = upload_ok(inst, text_pdf(["Cycle A."]), title=mark(uid("Cycle-A-")), type="other")["doc_id"]
    b = upload_ok(inst, text_pdf(["Cycle B."]), title=mark(uid("Cycle-B-")), type="other", replaces=a)["doc_id"]
    before = (doc(inst, a), doc(inst, b))
    msg = tool_error(inst, "docs_set_meta", doc_id=a, replaces=b, note="x")
    assert "cycle" in msg and "owner" in msg, msg
    assert (doc(inst, a), doc(inst, b)) == before


TOP_SECTIONS = ("Kernaussagen", "Wiederverwendbar", "Was funktioniert hat", "Offen", "## Verlauf")


def test_a35_topic_page_rules(unlocked):
    text = mcp_result(unlocked, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                               "clientInfo": {"name": "a35", "version": "1"}})["instructions"]
    assert len(text) <= 3000, len(text)
    t = text.lower()
    assert "vorlagen/themenseite.md" in t and re.search(r"page shape.{0,40}wiki_write", t, re.S), text
    assert re.search(r"rewrit.{0,150}read.{0,80}report", t, re.S), text
    d = {x["name"]: x["description"] for x in mcp_result(unlocked, "tools/list")["tools"]}
    w = d["wiki_write"]
    assert len(w) <= 2000 and all(need in w for need in TOP_SECTIONS + ("subagent", "](memo0://doc/")), w
    assert re.search(r"report.{0,80}type report", d["docs_ingest_inbox"], re.S), d["docs_ingest_inbox"]


def test_a36_topic_page_hints(unlocked):
    inst = unlocked
    seed(inst)
    top = ("# T\n\n## Kernaussagen\n- k\n\n## Wiederverwendbar\n- w\n\n## Was funktioniert hat / was nicht\n- f\n\n"
           "## Offen\n- o\n\n")
    verlauf = "## Verlauf\n- 2026-12-01: v\n"
    faulty = {"kein-verlauf": (top, r"no '## verlauf'"), "verlauf-zuerst": ("# T\n\n" + verlauf, r"nothing above '## verlauf'"),
              "ohne-kernaussagen": (top.replace("Kernaussagen", "Kern") + verlauf, r"no 'kernaussagen'"),
              "ohne-wiederverwendbar": (top.replace("Wiederverwendbar", "Bausteine") + verlauf, r"no 'wiederverwendbar'")}
    write = lambda path, content: inst.call("wiki_write", path=path, content=content, confirm_new=True,  # noqa: E731
                                            confirm_new_folder=True)
    for name, (content, rx) in faulty.items():
        r = write(f"trading/a36-{name}.md", content)
        hints = r.get("hints") or []
        assert r["ok"] is True and re.search(rx, " ".join(hints).lower()), (name, r)
        assert len(hints) == 1, (name, hints)
        for folder in ("trading/studien", "trading/berichte", "todos"):
            r = write(f"{folder}/a36-{name}.md", content)
            assert r["ok"] is True and not r.get("hints"), (folder, name, r)
    r = write("trading/a36-komplett.md", top + verlauf)
    assert r["ok"] is True and not r.get("hints"), r
    r = write("trading/a36-alt.md", "# Alt\n\nAbgeloest durch memo0://wiki/trading/a36-komplett.md\n")
    assert r["ok"] is True and not r.get("hints"), r


def test_sample_topic_page(unlocked):  # review B D7: every instance has the page the instructions point to
    inst, path = unlocked, "vorlagen/themenseite.md"
    for _ in range(2):  # fresh vault, then missing again after a start
        sample = page(inst, path)
        assert sample["exists"] and "[themenseite.md](themenseite.md)" in page(inst, "vorlagen/_index.md")["content"]
        r = inst.call("wiki_write", path=path, content=sample["content"], expected_version=sample["version"])
        assert r["ok"] is True and not r.get("hints"), r
        inst.sh("mcp", f'cd "$MEMO0_VAULT/wiki" && git rm -q {path} && git -c user.name=t -c user.email=t@m commit -qm rm')
        restart_mcp(inst)
    assert inst.unlock().status_code == 200  # new session after the restart (as in test_a25_index_on_start_and_unlock)


API = "pgrep -u hindsight -f hindsight-api"


@pytest.mark.slow
def test_hindsight_new_key_and_lock_leave_no_old_api(unlocked):
    """Bug fix round 18: after a new key one API with that key, also past start-all's 300 s health wait; none after lock."""
    inst = unlocked
    for key in ("memo0-test-other-key", llm_key()):
        assert inst.web.post("/llm-key", data={"llm_key": key}, auth=inst.auth()).status_code == 200
        time.sleep(5)
    t0, since = time.time(), time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 5))
    while time.time() - t0 < 330:
        inst.rpc("wiki_list")  # keeps the 2-min idle lock away
        time.sleep(20)
    pids = inst.sh("hindsight", API).split()
    assert len(pids) == 1 and int(inst.sh("hindsight", f"ps -o etimes= -p {pids[0]}")) < time.time() - t0 + 5
    env = inst.w("exec", "-u", "hindsight", "hindsight", "sh", "-c",  # root here may not read another uid's environ
                       f"tr '\\0' '\\n' </proc/{pids[0]}/environ | sed -n 's/^HINDSIGHT_API_LLM_API_KEY=//p' | tr -d '\\n' | sha256sum").stdout
    assert env == inst.sh("hindsight", "tr -d '\\n' </data/plain/config/llm_key | sha256sum")  # new key in use (hashes only)
    assert "cannot bind" not in inst.w("logs", "--since", since, "hindsight").stdout
    inst.lock()
    inst.wait(lambda: inst.sh("hindsight", API).strip() == "", 60)


def restart_count(inst, service: str) -> int:
    return int(inst.w("restart-count", service).stdout)


@pytest.mark.parametrize("service,tool,args", [("hindsight", "fact_recall", {"query": "restart check"}),
                                               ("mcp", "wiki_list", {})])
def test_a17_restart_after_kill(unlocked, service, tool, args):
    inst = unlocked
    n, t0 = restart_count(inst, service), time.time()
    inst.kill_main(service)
    inst.wait(lambda: restart_count(inst, service) == n + 1, 60)
    inst.wait(lambda: inst.rpc(tool, **args).json()["result"].get("isError") is False, 60 - (time.time() - t0))
    assert time.time() - t0 <= 60


@pytest.mark.slow
def test_a18_fresh_host_copy():
    root = vault_root() / "a18"
    subprocess.run(["rm", "-rf", str(root / "memo0")], check=True)
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "-q", str(REPO), str(root / "memo0")], check=True)
    clone = root / "memo0"
    example = (clone / "config.example.toml").read_text()
    cfg = tomllib.loads(example)
    cfg.update(instance_config("test3", 13112))
    cfg["public_url"] += "/a18-web"  # served under a path prefix that the proxy (Caddy) strips
    lines = []  # memo0.toml = config.example.toml with new values, its trailing comments kept
    for ln in example.splitlines():
        m = re.fullmatch(r"(\w+) *= *(.*?)( +#.*)?", ln)
        lines.append(toml_line(m[1], cfg[m[1]]) + (m[3] or "") if m else ln)
    (clone / "memo0.toml").write_text("\n".join(lines) + "\n")
    st = Stack("test3", cfg, clone / "memo0.toml")  # the wrapper builds test3 from this clone (fixed path)
    st.web = httpx.Client(base_url=f"http://127.0.0.1:{cfg['web_port']}", timeout=120)  # as behind Caddy
    st.wipe()
    try:
        st.w("config-set", input=(clone / "memo0.toml").read_text())  # keeps the example's comments
        st.w("up")
        st.wait(lambda: st.web.get("/status").status_code == 200, 120)
        assert 'name="new_passphrase"' in st.web.get("/").text
        st.setup()
        st.token = st.new_token("a18")
        pdf = scanned_page_pdf("Deckblatt.", "Der Wasserschaden wurde am Montag gemeldet. Hagelkorn.")
        res = upload_ok(st, pdf, title=uid("A18-"), type="notice")
        assert any(h["doc_id"] == res["doc_id"] and h["page"] == 2 for h in st.call("docs_search", query="Hagelkorn"))
        code = uid("a18code")
        assert st.call("fact_retain", text=f"The fresh host check code is {code}.")["ok"] is True
        assert any(code in h["text"] for h in st.call("fact_recall", query=f"fresh host check code {code}")["results"])
        r = st.web.get("/wiki/-/index", auth=st.auth())
        assert r.status_code == 200, r.text[:200]
        for title in ("Einstellungen", "Dokumente"):  # Otter's sidebar menu, followed as the browser would via Caddy
            href = urljoin(cfg["public_url"] + "/wiki/-/index", re.search(rf'<a href="([^"]*)">(?:(?!</a>).)*?{title}', r.text, re.S)[1])
            assert href.startswith(cfg["public_url"] + "/"), (title, href)
            assert st.web.get(href.removeprefix(cfg["public_url"]), auth=st.auth()).status_code == 200, (title, href)
        conf = json.loads(st.w("config").stdout)
        # the wrapper builds from its staged copy of the clone and binds its own copy of memo0.toml (r0b)
        allowed = (str(st.dir / "src"), str(st.dir / "memo0.toml"), str(cfg["data_dir"]), str(cfg["inbox_dir"]))
        for name, svc in conf["services"].items():
            for v in svc.get("volumes", []):
                if v["type"] == "bind":
                    assert v["source"].startswith(allowed), (name, v["source"])
            assert "build" in svc or not svc["image"].endswith(":latest"), name
        for df in clone.rglob("Dockerfile*"):
            for line in df.read_text().splitlines():
                if line.upper().startswith("FROM "):
                    image = line.split()[1]
                    assert ":" in image and not image.endswith(":latest"), (df.name, line)
    finally:
        st.down()
