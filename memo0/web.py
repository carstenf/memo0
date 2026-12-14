"""memo0 service: web on :8080 (setup/unlock/lock/status, passkey, Otter wiki proxy, documents list, PDF upload)
and MCP on :8081.

The web view uses a session cookie set by setup/unlock (no Basic auth). Idle lock: no MCP or web request
(except /status) for idle_minutes -> lock.
"""
import asyncio
import base64
import html
import json
import os
import re
from pathlib import Path
import secrets
import signal
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

import anyio
import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.background import BackgroundTask
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Route

from . import docs, keys, report, todos  # noqa: F401 (todos, report register their tools)
from .config import CFG, HINDSIGHT_URL, KEYS, LLM_KEY, PLAIN, SETTINGS, TOKENS, WIKI
from .mcp import LAST_ACTIVITY, auth_wrapper, ensure_sample, index_all, lock_file, mcp, vault_unlocked, write_file

COOKIE = "memo0_session"
P = urlsplit(CFG["public_url"]).path.rstrip("/")  # path prefix when served under a sub-path (Caddy strips it)
SESSIONS: set[str] = set()
VAULT_LOCK = asyncio.Lock()
CSP = ("default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; form-action 'self'; "
       "base-uri 'none'; frame-ancestors 'none'")
UNLOCK_JS = (Path(__file__).parent / "unlock.js").read_bytes()
PASSKEY_MSG = f"<p id=pkmsg></p><script src={P}/unlock.js></script>"
CSS = ("body{font:17px/1.5 -apple-system,sans-serif;max-width:760px;margin:0 auto;padding:12px 16px;"
       "background:#fbfaf7;color:#1d1d1b}@media(prefers-color-scheme:dark){body{background:#161615;color:#e9e7e2}}"
       "input,button{font:inherit;padding:8px;margin:4px 0}a{color:#2f5d50}pre{white-space:pre-wrap}")


def page(body: str, status: int = 200, head: str = "") -> HTMLResponse:
    title = html.escape(f"memo0 {CFG['name']}")
    return HTMLResponse(f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>{head}"
                        f"<title>{title}</title><style>{CSS}</style><h1>{title}</h1>{body}", status,
                        headers={"content-security-policy": CSP, "cache-control": "no-store"})


def form(action: str, field: str, label: str, extra: str = "") -> str:
    return (f'<form method="post" action="{P}{action}"><input type="password" name="{field}" '
            f'placeholder="{label}" required>{extra}<button>{label}</button></form>')


CLAUDE = CFG["llm_provider"] == "claude-code"  # fact extraction via a Claude Code login instead of an OpenAI key
KEY_FIELD = "" if CLAUDE else '<input type="password" name="llm_key" placeholder="OpenAI API key (facts)">'
CRED_FORM = (f"<form method=post action={P}/claude-login><button>Claude Code login (facts)</button></form>" if CLAUDE
             else form("/llm-key", "llm_key", "Save OpenAI key"))


def save_llm_key(key: str):
    """Stored only inside the vault; Hindsight reads it from there while unlocked (restarts on change)."""
    write_file(LLM_KEY, key.strip().encode())


def idle_minutes() -> int:
    """Saved on the settings page (in the vault), else memo0.toml's default; 0 = never."""
    try:
        return int(json.loads(SETTINGS.read_text())["idle_minutes"])
    except (OSError, ValueError, KeyError):
        return CFG["idle_minutes"]


def authed(request: Request) -> bool:
    return request.cookies.get(COOKIE) in SESSIONS


def refuse(request: Request, as_json: bool = False) -> Response | None:
    """Locked: 'locked' + unlock URL (lock also ends all sessions); unlocked without session: not logged in."""
    if vault_unlocked() and authed(request):
        return None
    err, code = ("not logged in", 401) if vault_unlocked() else ("locked", 503)
    if as_json:
        return JSONResponse({"error": err, **({"unlock_url": CFG["public_url"]} if code == 503 else {})}, code)
    return page(f"<p>{err.capitalize()}.</p><p><a href='{html.escape(CFG['public_url'])}'>Unlock</a></p>", code)


def unlocked_page() -> HTMLResponse:
    return page(f"<p>Unlocked.</p><p><a href={P}/wiki/>Continue</a></p>",
                head=f"<meta http-equiv=refresh content='0;url={P}/wiki/'>")


def with_session(resp: Response) -> Response:
    token = secrets.token_urlsafe(32)
    SESSIONS.add(token)
    resp.set_cookie(COOKIE, token, httponly=True, samesite="strict", secure=CFG["public_url"].startswith("https"), path=P + "/")
    return resp


def ensure_layout():
    """Vault layout after each unlock: wiki git repo, token file, temp dir (uploads spool inside the vault), indexes."""
    for d in (WIKI, TOKENS.parent, PLAIN / "tmp"):
        d.mkdir(parents=True, exist_ok=True)
    if not (WIKI / ".git").exists():
        subprocess.run(["git", "init", "-q", str(WIKI)], check=True)
        subprocess.run(["git", "-C", str(WIKI), "-c", "user.name=memo0", "-c", "user.email=memo0@memo0", "commit",
                        "-q", "--allow-empty", "-m", "init"], check=True)
    if not TOKENS.exists():
        TOKENS.write_text(json.dumps({"tokens": []}))
    tempfile.tempdir = str(PLAIN / "tmp")
    try:  # best effort: e.g. a stale .git/index.lock must not block start or unlock; the next wiki_write regenerates it
        ensure_sample()
        index_all()
        report.init_counter()
    except Exception as e:
        print(f"index regeneration skipped: {type(e).__name__}", flush=True)


SEEN = {"state": None, "fifo": None}  # vault state as last logged or found at start, controller FIFO inode then


def fifo_inode():
    try:
        return os.stat(keys.CTL / "cmd").st_ino
    except OSError:
        return None


def log_vault(event: str, cause: str):
    """Lock log (PRD v1.5 3.5): one line per event, never content or secrets."""
    if event in ("unlocked", "locked"):  # unlock-failed changes nothing: an open vault stays watched
        SEEN.update(state=event, fifo=fifo_inode())
    print(f"memo0 vault {event} cause={cause} at={time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}", flush=True)


async def vault_cmd(cmd: str, pw: str = "", cause: str = "") -> str:
    async with VAULT_LOCK:
        r = await anyio.to_thread.run_sync(keys.command, cmd, pw)
        if r == "unlocked":
            await anyio.to_thread.run_sync(ensure_layout)
            LAST_ACTIVITY[0] = time.time()
            report.kick()  # catch-up at unlock when the last report is a week old
        if r == "locked":
            SESSIONS.clear()
        if cmd in ("init", "unlock"):
            log_vault("unlocked" if r == "unlocked" else "unlock-failed", cause)
        elif r in ("locked", "wiped"):
            log_vault("locked", cause)
        return r


def fifo_reader() -> bool:
    """Is the vault controller listening? Opening without writing gives it EOF; its reply "unknown" is removed."""
    try:
        os.close(os.open(keys.CTL / "cmd", os.O_WRONLY | os.O_NONBLOCK))
    except OSError:  # ENXIO: no reader
        return False
    time.sleep(0.5)
    (keys.CTL / "reply").unlink(missing_ok=True)
    return True


async def external_change() -> str | None:
    """Cause of a lock mcp did not send: the vault container stopped or restarted (FIFO without reader, or a new FIFO:
    vault.sh recreates it at start) or its loop reset a dead mount (same FIFO, reader present)."""
    lost = lambda: SEEN["state"] == "unlocked" and keys.state() == "locked" and not VAULT_LOCK.locked()  # noqa: E731
    if not lost():
        return None
    await asyncio.sleep(3)  # a stopping vault container has exited by then
    if not lost():
        return None
    async with VAULT_LOCK:
        reader = await anyio.to_thread.run_sync(fifo_reader)
    return "dead-mount" if reader and fifo_inode() == SEEN["fifo"] else "vault-stop"


async def home(request: Request):
    if not KEYS.exists():
        return page("<p>First run: choose the passphrase.</p>"
                    + form("/setup", "new_passphrase", "Set passphrase", KEY_FIELD))
    if vault_unlocked() and authed(request):
        return RedirectResponse(f"{P}/wiki/", 303)  # start on the wiki; settings at /settings
    return page(("<p>Unlocked - log in.</p>" if vault_unlocked() else "<p>Locked.</p>")
                + form("/unlock", "passphrase", "Unlock")
                + ("<p><button id=pkunlock>Unlock with passkey</button></p>" if keys.passkeys() else "") + PASSKEY_MSG)


async def settings(request: Request):
    if r := refuse(request):
        return r
    return page(f"<p>Unlocked.</p><p><a href={P}/wiki/>Wiki</a> · <a href={P}/docs>Dokumente</a></p>"
                    f"<form method=post action={P}/upload enctype=multipart/form-data><input type=file name=file "
                    "accept=application/pdf required><input name=title placeholder=Title required>"
                    f"<input name=type placeholder='{'|'.join(CFG['doc_types'])}' required>"
                    "<input type=date name=valid_from><input type=date name=valid_to>"
                    "<input name=replaces placeholder='replaces doc_id'><input name=note placeholder=Note>"
                    "<button>Upload PDF</button></form>" + CRED_FORM
                    + "<p><input type=password id=pkpass placeholder=Passphrase><button id=pkreg>Register passkey"
                    f"</button></p><form method=post action={P}/settings/idle><input name=idle_minutes inputmode=numeric "
                    f'value="{idle_minutes()}"><button>Lock after N minutes (0 = never)</button></form>'
                    f"<form method=post action={P}/settings/consolidate><input name=consolidate_at placeholder='HH:MM (UTC)' "
                    f'value="{html.escape(report.load(SETTINGS, {}).get("consolidate_at", ""))}"><button>Consolidate at '
                    "(UTC; empty = ask when due)</button></form>"
                    f"<form method=post action={P}/lock><button>Lock</button></form>" + PASSKEY_MSG)


async def setup(request: Request):
    """All or nothing: keys.json is written last; on any failure the new vault is wiped, so setup can run again."""
    if KEYS.exists():
        return page("<p>Already set up.</p>", 409)
    f = await request.form()
    pw, wraps = await anyio.to_thread.run_sync(keys.create, f.get("new_passphrase", ""))
    try:
        r = await vault_cmd("init", pw, "setup")
        if r == "exists":
            return page("<p>The data dir holds a vault but no keys.json: restore keys.json from a backup "
                        "(or delete the vault's cipher dir to start empty).</p>", 409)
        if r != "unlocked":
            raise RuntimeError(r)
        if f.get("llm_key"):
            await anyio.to_thread.run_sync(save_llm_key, f["llm_key"])
        await anyio.to_thread.run_sync(keys.save, wraps)
    except Exception as e:
        print(f"setup failed: {type(e).__name__}: {e}", flush=True)
        await vault_cmd("wipe", cause="setup")
        return page("<p>Setup failed; nothing was kept. Try again.</p>", 500)
    return with_session(unlocked_page())


async def unlock(request: Request):
    phrase = (await request.form()).get("passphrase", "")
    pw = await anyio.to_thread.run_sync(keys.unwrap, phrase) if KEYS.exists() else None
    if pw is None:
        log_vault("unlock-failed", "passphrase")
        return page("<p>Wrong passphrase.</p>" + form("/unlock", "passphrase", "Unlock"), 403)
    if not vault_unlocked() and await vault_cmd("unlock", pw, "passphrase") != "unlocked":
        return page("<p>Unlock failed.</p>", 500)
    return with_session(unlocked_page())


async def passkey_info(request: Request):
    return JSONResponse({"salt": await anyio.to_thread.run_sync(keys.prf_salt), "creds": keys.passkeys()})


async def passkey_register(request: Request):
    """After unlock: wrap the vault password (unwrapped with the passphrase again) under the passkey's PRF key."""
    if r := refuse(request, as_json=True):
        return r
    b = await request.json()
    ok = await anyio.to_thread.run_sync(keys.add_passkey, b.get("passphrase", ""), b.get("cred", ""),
                                        base64.b64decode(b.get("prf", "")))
    return JSONResponse({"ok": True} if ok else {"error": "wrong passphrase"}, 200 if ok else 403)


async def passkey_unlock(request: Request):
    b = await request.json()
    pw = await anyio.to_thread.run_sync(keys.unwrap_passkey, b.get("cred", ""), base64.b64decode(b.get("prf", "")))
    if pw is None:
        log_vault("unlock-failed", "passkey")
        return JSONResponse({"error": "passkey not accepted"}, 403)
    if not vault_unlocked() and await vault_cmd("unlock", pw, "passkey") != "unlocked":
        return JSONResponse({"error": "unlock failed"}, 500)
    return with_session(JSONResponse({"ok": True}))


async def lock(request: Request):
    if r := refuse(request):
        return r
    await vault_cmd("lock", cause="manual")
    return page("<p>Locked.</p>")


async def set_idle(request: Request):
    if r := refuse(request):
        return r
    v = str((await request.form()).get("idle_minutes", "")).strip() or "0"
    if not v.isdecimal():
        return page(f"<p>Whole minutes, 0 = never.</p><p><a href={P}/settings>Back</a></p>", 400)
    report.save(SETTINGS, report.load(SETTINGS, {}) | {"idle_minutes": (n := int(v))})
    return page(f"<p>Saved: {f'lock after {n} min' if n else 'never'}.</p><p><a href={P}/settings>Continue</a></p>")


async def set_consolidate(request: Request):
    """N25: fixed time for the consolidation run instead of asking (empty = ask)."""
    if r := refuse(request):
        return r
    v = str((await request.form()).get("consolidate_at", "")).strip()
    if v and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v):
        return page(f"<p>HH:MM UTC (24 h), empty = ask.</p><p><a href={P}/settings>Back</a></p>", 400)
    report.save(SETTINGS, report.load(SETTINGS, {}) | {"consolidate_at": v})
    if v and v <= time.strftime("%H:%M", time.gmtime()):  # already passed today: the first run is tomorrow
        report.save(report.CONSOL, report.load(report.CONSOL, {}) | {"at_day": report.day(time.time())})
    return page(f"<p>Saved: {f'consolidation at {v} UTC' if v else 'ask when due'}.</p><p><a href={P}/settings>Continue</a></p>")


async def llm_key(request: Request):
    if r := refuse(request):
        return r
    await anyio.to_thread.run_sync(save_llm_key, (await request.form()).get("llm_key", ""))
    return page(f"<p>Key saved; Hindsight restarts with it.</p><p><a href={P}/settings>Continue</a></p>")


async def claude_login(request: Request):
    """Step 1: start `claude setup-token` in the hindsight container and show its login URL."""
    if r := refuse(request):
        return r
    url = await anyio.to_thread.run_sync(keys.command, "start", "", 40, "cc_cmd", "cc_reply")
    if not url.startswith("https://"):
        return page(f"<p>Claude Code login could not start ({html.escape(url)}).</p>", 500)
    return page(f"<p>1. Open <a href='{html.escape(url)}' target=_blank rel=noreferrer>the Claude login</a>, sign in "
                "and copy the code.</p><p>2. Paste it here:</p>" + form("/claude-login/code", "code", "Save login"))


async def claude_code(request: Request):
    """Step 2: paste the code; the token goes straight into the vault and Hindsight restarts with it."""
    if r := refuse(request):
        return r
    code = "".join((await request.form()).get("code", "").split())
    r = await anyio.to_thread.run_sync(keys.command, "code", code, 70, "cc_cmd", "cc_reply")
    return page(f"<p>Login saved; Hindsight restarts with it.</p><p><a href={P}/settings>Continue</a></p>" if r == "ok"
                else f"<p>Login failed ({html.escape(r)}); start again.</p><p><a href={P}/settings>Back</a></p>",
                200 if r == "ok" else 400)


async def status(request: Request):
    hs = "down"
    if vault_unlocked():
        try:
            async with httpx.AsyncClient(timeout=3) as c:
                hs = "ready" if (await c.get(f"{HINDSIGHT_URL}/health")).status_code == 200 else "starting"
        except httpx.HTTPError:
            hs = "starting"
    return JSONResponse({"state": "unlocked" if vault_unlocked() else "locked", "hindsight": hs})


OTTER = httpx.AsyncClient(base_url="http://otter:8080", timeout=60)
OWNER = {"x-otterwiki-name": "owner (otter)", "x-otterwiki-email": "owner@memo0",
         "x-otterwiki-permissions": "READ,WRITE"}
MOUNT = (P + "/wiki").encode()  # Otter is mounted here (otter/otter.sh)
HOP = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade"}


async def wiki(request: Request):
    """Proxy to Otter (streaming) after memo0's session check, as the owner with READ,WRITE (never ADMIN/UPLOAD).
    Edit lock: opening Otter's editor for a page locks it against wiki_write; save or cancel ends it."""
    if r := refuse(request):
        return r
    path = request.url.path  # /wiki/... (Caddy stripped the prefix); Otter is mounted at P/wiki
    rel = path.removeprefix("/wiki/")
    if not rel and request.method == "GET":  # start page: Otter's page index (the wiki has no root page)
        return RedirectResponse(f"{P}/wiki/-/index", 303)
    if m := re.fullmatch(r"(.+)/edit(/[^/]+)?", rel):  # Otter's editor (views.py:559-560)
        write_file(lock_file(m[1]), b"")
    if request.method == "GET" and request.headers.get("referer", "").split("?")[0].endswith(path + "/edit"):
        lock_file(rel).unlink(missing_ok=True)  # Otter's cancel: a link from the editor back to the page
    # client-sent Otter auth headers go, also as x_otterwiki_* (uwsgi maps "_" and "-" to the same variable)
    headers = [(k, v) for k, v in request.headers.items() if k not in HOP and not k.replace("_", "-").startswith("x-otterwiki-")
               and k != "cookie"] + list(OWNER.items())
    cookies = "; ".join(f"{k}={v}" for k, v in request.cookies.items() if k != COOKIE)
    if cookies:
        headers.append(("cookie", cookies))
    req = OTTER.build_request(request.method, P + path, params=request.url.query, headers=headers,
                              content=request.stream() if request.method in ("POST", "PUT") else None)
    try:
        up = await OTTER.send(req, stream=True)
    except httpx.HTTPError:
        return page("<p>Wiki is starting, this page reloads itself.</p>", 503, "<meta http-equiv=refresh content=3>")
    if (m := re.fullmatch(r"(.+)/save", rel)) and request.method == "POST" and up.status_code < 400:
        lock_file(m[1]).unlink(missing_ok=True)  # Otter's save (views.py:570)
    hdrs = [(k.encode(), v.encode()) for k, v in up.headers.multi_items() if k.lower() not in HOP]
    if not up.headers.get("content-type", "").startswith("text/html"):
        resp = StreamingResponse(up.aiter_raw(), up.status_code, background=BackgroundTask(up.aclose))
        resp.raw_headers = hdrs
        return resp
    # kept because Otter's templates write href="/<page>" without its mount (SCRIPT_NAME): sidebar tree
    # menutree.html:18-30 and wiki.py:552; add the mount (no upstream fix, decision 2026-11-24 21:51)
    body = re.sub(rb'href="/(?!' + re.escape(MOUNT[1:]) + rb'/)', b'href="' + MOUNT + b'/', await up.aread())
    body = link_memo0(body)
    await up.aclose()
    resp = Response(body, up.status_code)
    resp.raw_headers = [h for h in hdrs if h[0] != b"content-length"] + [(b"content-length", str(len(body)).encode())]
    return resp


M0 = rb"memo0://(?:doc/[^\"'&#\s</]+|wiki/[^\"'&#\s<]+)(?:#[^\"'&\s<]*)?"
NO_LINK = re.compile(rb"<(/?)(a|code|pre|script|style|textarea|title)\b", re.I)


def m0_url(target: bytes) -> bytes:
    """memo0://doc/<id> -> the current version's PDF, memo0://wiki/<path>[.md] -> its Otter page; #anchor kept."""
    target, _, frag = target.partition(b"#")
    kind, path = target[8:].split(b"/", 1)
    url = P.encode() + b"/docs/" + path + b"/current" if kind == b"doc" else MOUNT + b"/" + path.removesuffix(b".md")
    return url + (b"#" + frag if frag else b"")


def bare_link(m) -> bytes:
    t = m[0].rstrip(b".,;:!?)")  # sentence punctuation after the link is not part of it
    return b'<a href="' + m0_url(t) + b'">' + t + b"</a>" + m[0][len(t):]


def link_memo0(body: bytes) -> bytes:
    """memo0:// hrefs and bare memo0:// text in a rendered page become links (the stored text stays as it is)."""
    body = re.sub(rb'href="(' + M0 + rb')"', lambda m: b'href="' + m0_url(m[1]) + b'"', body)
    out, skip = [], 0
    for part in re.split(rb"(<[^>]*>)", body):  # text between tags only, not inside links, code or the editor
        if part.startswith(b"<"):
            if m := NO_LINK.match(part):
                skip = max(0, skip + (-1 if m[1] else 1))
        elif not skip and b"memo0://" in part:
            part = re.sub(M0, bare_link, part)
        out.append(part)
    return b"".join(out)


async def documents(request: Request):
    """Documents list; each row opens the original PDF inline (an original exists exactly for indexed documents)."""
    if r := refuse(request):
        return r
    if (doc_id := request.path_params.get("doc_id")) is not None:
        if request.url.path.endswith("/current") and (cur := await anyio.to_thread.run_sync(docs.current_version,
                                                                                               doc_id)) != doc_id:
            return RedirectResponse(f"{P}/docs/{cur}", 302)  # wiki links open the current version of a document
        if not (f := docs.ORIG / f"{doc_id}.pdf").is_file():
            return page("<p>No such document.</p>", 404)
        return Response(f.read_bytes(), media_type="application/pdf",
                        headers={"content-disposition": "inline", "cache-control": "no-store"})

    def row(d):
        date = " - ".join(x for x in (d["valid_from"], d["valid_to"]) if x) or d["added_at"][:10]
        state = "" if d["status"] == "active" else " (replaced)"
        return (f"<tr><td><a href='{P}/docs/{html.escape(d['doc_id'])}'>{html.escape(d['title'])}</a>{state}</td>"
                f"<td>{html.escape(date)}</td><td>{d['pages']} p.</td><td>{html.escape(d['type'])}</td></tr>")
    return page(f"<p><a href={P}/wiki/>Wiki</a> · <a href={P}/settings>Einstellungen</a></p><table>"
                + "".join(map(row, await anyio.to_thread.run_sync(docs.list_docs))) + "</table>")


async def upload(request: Request):
    if r := refuse(request, as_json=True):
        return r
    f = await request.form(max_files=1, max_fields=10)
    file = f.get("file")
    if not hasattr(file, "read"):
        return JSONResponse({"error": "file missing"}, 400)
    data = await file.read()
    meta = {k: (f.get(k) or None) for k in ("title", "type", "valid_from", "valid_to", "replaces", "note")}
    try:
        res = await anyio.to_thread.run_sync(lambda: docs.ingest_pdf(
            data, meta["title"], meta["type"], meta["valid_from"], meta["valid_to"], meta["replaces"], meta["note"],
            None, "web"))
    except docs.IngestError as e:
        return JSONResponse({"error": str(e)}, 400)
    finally:
        await f.close()
    return JSONResponse(res)


def track(app):
    async def wrapped(scope, receive, send):
        if scope["type"] == "http" and scope["path"] != "/status" and authed(Request(scope)):
            LAST_ACTIVITY[0] = time.time()
        await app(scope, receive, send)
    return wrapped


web = Starlette(routes=[
    Route("/", home), Route("/settings", settings), Route("/settings/idle", set_idle, methods=["POST"]),
    Route("/settings/consolidate", set_consolidate, methods=["POST"]),
    Route("/setup", setup, methods=["POST"]), Route("/unlock", unlock, methods=["POST"]),
    Route("/lock", lock, methods=["POST"]), Route("/status", status),
    Route("/wiki/{path:path}", wiki, methods=["GET", "POST"]), Route("/docs", documents),
    Route("/docs/{doc_id}", documents), Route("/docs/{doc_id}/current", documents),
    Route("/upload", upload, methods=["POST"]), Route("/llm-key", llm_key, methods=["POST"]),
    Route("/unlock.js", lambda r: Response(UNLOCK_JS, media_type="text/javascript")), Route("/passkey", passkey_info),
    Route("/passkey/register", passkey_register, methods=["POST"]),
    Route("/passkey/unlock", passkey_unlock, methods=["POST"]),
    Route("/claude-login", claude_login, methods=["POST"]), Route("/claude-login/code", claude_code, methods=["POST"])])


async def idle_lock():
    checked = 0.0
    while True:
        await asyncio.sleep(10)
        try:
            if vault_unlocked() and time.time() - checked > 3600:  # weekly report: due check once an hour
                checked = time.time()
                report.kick()
            if vault_unlocked():
                report.scheduled()
            if vault_unlocked() and (m := idle_minutes()) and time.time() - LAST_ACTIVITY[0] > m * 60:
                await vault_cmd("lock", cause="idle")
            elif cause := await external_change():
                log_vault("locked", cause)
                SESSIONS.clear()
        except Exception as e:  # one failed tick must not end mcp (no content in the log)
            print(f"memo0 idle loop: {type(e).__name__}", flush=True)


def on_stop(sig, frame):
    """SIGTERM/SIGINT (uvicorn re-raises it after its shutdown): log the vault state mcp leaves, then stop as before."""
    log_vault("unlocked" if vault_unlocked() else "locked", "mcp-stop")
    signal.signal(sig, signal.SIG_DFL)
    signal.raise_signal(sig)


async def serve():
    SEEN.update(state="unlocked" if vault_unlocked() else "locked", fifo=fifo_inode())  # start: no line
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, on_stop)
    if vault_unlocked():
        await anyio.to_thread.run_sync(ensure_layout)
    servers = [uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=port, log_level="warning", access_log=False,
                                             server_header=False))
               for app, port in ((track(web), 8080), (auth_wrapper(mcp.streamable_http_app()), 8081))]
    await asyncio.gather(idle_lock(), *(s.serve() for s in servers))


def main():
    os.umask(0o077)  # files/dirs memo0 (and git, SQLite) creates in the vault: 0600/0700
    asyncio.run(serve())
