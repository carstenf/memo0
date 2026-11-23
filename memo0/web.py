"""memo0 service: web on :8080 (setup/unlock/lock/status, passkey, read-only wiki view, PDF upload)
and MCP on :8081.

The web view uses a session cookie set by setup/unlock (no Basic auth). Idle lock: no MCP or web request
(except /status) for idle_minutes -> lock.
"""
import asyncio
import base64
import html
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

import anyio
import httpx
import uvicorn
from markdown_it import MarkdownIt
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from . import docs, keys, todos  # noqa: F401 (todos registers the todo tools)
from .config import CFG, HINDSIGHT_URL, KEYS, LLM_KEY, PLAIN, TOKENS, WIKI
from .mcp import LAST_ACTIVITY, auth_wrapper, mcp, safe_path, vault_unlocked, write_file

COOKIE = "memo0_session"
P = urlsplit(CFG["public_url"]).path.rstrip("/")  # path prefix when served under a sub-path (Caddy strips it)
SESSIONS: set[str] = set()
VAULT_LOCK = asyncio.Lock()
CSP = ("default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; form-action 'self'; "
       "base-uri 'none'; frame-ancestors 'none'")
MD = MarkdownIt("commonmark", {"html": False}).enable("table")
UNLOCK_JS = (Path(__file__).parent / "unlock.js").read_bytes()
PASSKEY_MSG = f"<p id=pkmsg></p><script src={P}/unlock.js></script>"
CSS = ("body{font:17px/1.5 -apple-system,sans-serif;max-width:760px;margin:0 auto;padding:12px 16px;"
       "background:#fbfaf7;color:#1d1d1b}@media(prefers-color-scheme:dark){body{background:#161615;color:#e9e7e2}}"
       "input,button{font:inherit;padding:8px;margin:4px 0}a{color:#2f5d50}pre{white-space:pre-wrap}")


def page(body: str, status: int = 200) -> HTMLResponse:
    title = html.escape(f"memo0 {CFG['name']}")
    return HTMLResponse(f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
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


def with_session(resp: Response) -> Response:
    token = secrets.token_urlsafe(32)
    SESSIONS.add(token)
    resp.set_cookie(COOKIE, token, httponly=True, samesite="strict", secure=CFG["public_url"].startswith("https"), path=P + "/")
    return resp


def ensure_layout():
    """Vault layout after each unlock: wiki git repo, token file, temp dir (uploads spool inside the vault)."""
    for d in (WIKI, TOKENS.parent, PLAIN / "tmp"):
        d.mkdir(parents=True, exist_ok=True)
    if not (WIKI / ".git").exists():
        subprocess.run(["git", "init", "-q", str(WIKI)], check=True)
        subprocess.run(["git", "-C", str(WIKI), "-c", "user.name=memo0", "-c", "user.email=memo0@memo0", "commit",
                        "-q", "--allow-empty", "-m", "init"], check=True)
    if not TOKENS.exists():
        TOKENS.write_text(json.dumps({"tokens": []}))
    tempfile.tempdir = str(PLAIN / "tmp")


async def vault_cmd(cmd: str, pw: str = "") -> str:
    async with VAULT_LOCK:
        r = await anyio.to_thread.run_sync(keys.command, cmd, pw)
        if r == "unlocked":
            await anyio.to_thread.run_sync(ensure_layout)
            LAST_ACTIVITY[0] = time.time()
        if r == "locked":
            SESSIONS.clear()
        return r


async def home(request: Request):
    if not KEYS.exists():
        return page("<p>First run: choose the passphrase.</p>"
                    + form("/setup", "new_passphrase", "Set passphrase", KEY_FIELD))
    if vault_unlocked() and authed(request):
        return page(f"<p>Unlocked.</p><p><a href={P}/wiki/>Wiki</a></p>"
                    f"<form method=post action={P}/upload enctype=multipart/form-data><input type=file name=file "
                    "accept=application/pdf required><input name=title placeholder=Title required>"
                    f"<input name=type placeholder='{'|'.join(CFG['doc_types'])}' required>"
                    "<input type=date name=valid_from><input type=date name=valid_to>"
                    "<input name=replaces placeholder='replaces doc_id'><input name=note placeholder=Note>"
                    "<button>Upload PDF</button></form>" + CRED_FORM
                    + "<p><input type=password id=pkpass placeholder=Passphrase><button id=pkreg>Register passkey"
                    f"</button></p><form method=post action={P}/lock><button>Lock</button></form>" + PASSKEY_MSG)
    return page(("<p>Unlocked - log in.</p>" if vault_unlocked() else "<p>Locked.</p>")
                + form("/unlock", "passphrase", "Unlock")
                + ("<p><button id=pkunlock>Unlock with passkey</button></p>" if keys.passkeys() else "") + PASSKEY_MSG)


async def setup(request: Request):
    """All or nothing: keys.json is written last; on any failure the new vault is wiped, so setup can run again."""
    if KEYS.exists():
        return page("<p>Already set up.</p>", 409)
    f = await request.form()
    pw, wraps = await anyio.to_thread.run_sync(keys.create, f.get("new_passphrase", ""))
    try:
        r = await vault_cmd("init", pw)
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
        await vault_cmd("wipe")
        return page("<p>Setup failed; nothing was kept. Try again.</p>", 500)
    return with_session(page(f"<p>Unlocked.</p><p><a href={P}/>Continue</a></p>"))


async def unlock(request: Request):
    phrase = (await request.form()).get("passphrase", "")
    pw = await anyio.to_thread.run_sync(keys.unwrap, phrase) if KEYS.exists() else None
    if pw is None:
        return page("<p>Wrong passphrase.</p>" + form("/unlock", "passphrase", "Unlock"), 403)
    if not vault_unlocked() and await vault_cmd("unlock", pw) != "unlocked":
        return page("<p>Unlock failed.</p>", 500)
    return with_session(page(f"<p>Unlocked.</p><p><a href={P}/>Continue</a></p>"))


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
        return JSONResponse({"error": "passkey not accepted"}, 403)
    if not vault_unlocked() and await vault_cmd("unlock", pw) != "unlocked":
        return JSONResponse({"error": "unlock failed"}, 500)
    return with_session(JSONResponse({"ok": True}))


async def lock(request: Request):
    if r := refuse(request):
        return r
    await vault_cmd("lock")
    return page("<p>Locked.</p>")


async def llm_key(request: Request):
    if r := refuse(request):
        return r
    await anyio.to_thread.run_sync(save_llm_key, (await request.form()).get("llm_key", ""))
    return page(f"<p>Key saved; Hindsight restarts with it.</p><p><a href={P}/>Continue</a></p>")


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
    return page(f"<p>Login saved; Hindsight restarts with it.</p><p><a href={P}/>Continue</a></p>" if r == "ok"
                else f"<p>Login failed ({html.escape(r)}); start again.</p><p><a href={P}/>Back</a></p>",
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


async def wiki(request: Request):
    if r := refuse(request):
        return r
    path = request.path_params["path"]
    if not path or path.endswith("/"):
        pages = sorted(str(p.relative_to(WIKI)) for p in WIKI.rglob("*.md") if ".git" not in p.parts)
        items = "".join(f"<li><a href='{P}/wiki/{html.escape(p)}'>{html.escape(p)}</a>" for p in pages
                        if p.startswith(path))
        return page(f"<ul>{items}</ul>")
    try:
        full = safe_path(path)
    except ValueError:
        return page("<p>Invalid path.</p>", 400)
    if not full.is_file():
        return page("<p>No such page.</p>", 404)
    return page(f"<p><a href={P}/wiki/>Wiki</a> / {html.escape(path)}</p>" + MD.render(full.read_text()))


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
        if scope["type"] == "http" and scope["path"] != "/status":
            LAST_ACTIVITY[0] = time.time()
        await app(scope, receive, send)
    return wrapped


web = Starlette(routes=[
    Route("/", home), Route("/setup", setup, methods=["POST"]), Route("/unlock", unlock, methods=["POST"]),
    Route("/lock", lock, methods=["POST"]), Route("/status", status), Route("/wiki/{path:path}", wiki),
    Route("/upload", upload, methods=["POST"]), Route("/llm-key", llm_key, methods=["POST"]),
    Route("/unlock.js", lambda r: Response(UNLOCK_JS, media_type="text/javascript")), Route("/passkey", passkey_info),
    Route("/passkey/register", passkey_register, methods=["POST"]),
    Route("/passkey/unlock", passkey_unlock, methods=["POST"]),
    Route("/claude-login", claude_login, methods=["POST"]), Route("/claude-login/code", claude_code, methods=["POST"])])


async def idle_lock():
    while True:
        await asyncio.sleep(10)
        if vault_unlocked() and time.time() - LAST_ACTIVITY[0] > CFG["idle_minutes"] * 60:
            await vault_cmd("lock")


async def serve():
    if vault_unlocked():
        await anyio.to_thread.run_sync(ensure_layout)
    servers = [uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=port, log_level="warning", access_log=False,
                                             server_header=False))
               for app, port in ((track(web), 8080), (auth_wrapper(mcp.streamable_http_app()), 8081))]
    await asyncio.gather(idle_lock(), *(s.serve() for s in servers))


def main():
    os.umask(0o077)  # files/dirs memo0 (and git, SQLite) creates in the vault: 0600/0700
    asyncio.run(serve())
