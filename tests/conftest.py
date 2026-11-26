"""Test harness for the memo0 acceptance tests (PRD v1 section 5).

Contract the implementation must meet (all tests rely on it):
- Stack: `docker compose -p memo0-<name> up -d --build` in the repo, config from $MEMO0_CONFIG
  (default ./memo0.toml). Services `vault`, `pg`, `hindsight`, `mcp` (MCP + web), `otter`, each `init: true`.
- Web (port web_port): GET / shows a form field `new_passphrase` (first run) or `passphrase`;
  POST /setup (new_passphrase), POST /unlock (passphrase) -> 200 unlocked / 403 locked;
  POST /lock; GET /status -> {"state": "locked|unlocked", "hindsight": "ready|..."}.
  /status does not count as activity for the idle lock.
  Upload POST /upload (multipart: file, title, type, valid_from, valid_to, replaces, note) and the
  documents list GET /docs (one <tr> per document; its link opens the original PDF) need the session
  cookie memo0_session set by /setup or /unlock.
- Wiki view: service `otter` (An Otter Wiki, no host port), proxied by the web at /wiki/ with the same
  session: page /wiki/<p> = wiki file <p>.md, editor GET /wiki/<p>/edit, save POST /wiki/<p>/save
  (csrf_token from the editor, content, commit). Edit locks: one file per page under
  $MEMO0_VAULT/otter/locks/, age by mtime.
- Idle lock (v1.1): GET /settings shows an input idle_minutes with value="<current>"; POST /settings/idle
  (idle_minutes, 0 or empty = never) needs the session; stored in the vault; memo0.toml idle_minutes (0 = never) is the default.
- MCP (port mcp_port, path mcp_path, default /mcp): stateless JSON-RPC, bearer token. Locked: HTTP 503
  {"error": "locked", "unlock_url": public_url}.
- Tokens: `docker compose exec -T mcp memo0-admin token-add <client> <scope>...` prints the token.
- Inside `mcp`, $MEMO0_VAULT is the plaintext vault root and $MEMO0_VAULT/wiki the wiki git repo.
- Link scheme for documents: memo0://doc/<doc_id>.
- keys.json in data_dir: {"wraps": [{"kind": "passphrase", "salt", "n", "r", "p", "nonce", "ct"}, ...]}
  (base64 fields), ct = AES-GCM(scrypt(passphrase), vault password).
- Migration: `docker compose run --rm -v <src>:/src:ro mcp memo0-migrate /src [--dry-run]`
  prints {"pages": n, "docs": n, "facts": n}.
Environment: MEMO0_TESTDATA (test vault root), optional MEMO0_TEST_LLM_KEY_FILE (Hindsight LLM key,
posted to /setup as llm_key; the key is stored only inside the vault).
"""
import base64
import json
import os
import secrets
import subprocess
import time
from pathlib import Path

import httpx
import pymupdf
import pytest

REPO = Path(__file__).resolve().parent.parent
START = time.strftime("%Y-%m-%d %H:%M:%S")
SCOPES = ["facts:r", "facts:w", "wiki:r", "wiki:w", "docs:r", "docs:w"]


def vault_root() -> Path:
    root = os.environ.get("MEMO0_TESTDATA")
    if not root:
        pytest.exit("set MEMO0_TESTDATA to the test vault root", returncode=2)
    return Path(root)


def austausch() -> Path:
    return Path(subprocess.run(["serverconf", "get", "austausch"], capture_output=True,
                               text=True, check=True).stdout.strip())


def toml_line(k, v) -> str:
    if isinstance(v, bool):
        return f"{k} = {str(v).lower()}"
    if isinstance(v, (int, float)):
        return f"{k} = {v}"
    if isinstance(v, list):
        return f"{k} = [{', '.join(json.dumps(x) for x in v)}]"
    return f"{k} = {json.dumps(str(v))}"


def instance_config(name: str, base_port: int, root: Path) -> dict:
    cfg = {
        "name": name, "data_dir": root / name / "vault", "inbox_dir": austausch() / f"memo0-{name}",
        "bind": "127.0.0.1", "web_port": base_port, "mcp_port": base_port + 1,
        "llm_provider": "openai", "llm_model": "gpt-4o-mini", "idle_minutes": 2, "public_url": f"http://127.0.0.1:{base_port}",
        "doc_types": ["policy", "contract", "notice", "other"],
    }
    return cfg


def llm_key() -> str:
    """Hindsight LLM key for the test setup page (read from MEMO0_TEST_LLM_KEY_FILE; never printed).

    The file is either the raw key or env style: the value of the first non-comment OPENAI_API_KEY= line.
    """
    f = os.environ.get("MEMO0_TEST_LLM_KEY_FILE")
    lines = [ln.strip() for ln in Path(f).read_text().splitlines() if ln.strip() and not ln.strip().startswith("#")] if f else []
    env = [ln.split("=", 1)[1].strip().strip("'\"") for ln in lines if ln.startswith("OPENAI_API_KEY=")]
    return (env or lines or [""])[0]


def write_toml(path: Path, cfg: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(toml_line(k, v) for k, v in cfg.items()) + "\n")


class SessionAuth(httpx.Auth):
    def __init__(self, session):
        self.session = session

    def auth_flow(self, request):
        request.headers["cookie"] = f"memo0_session={self.session}"
        yield request


class Stack:
    def __init__(self, name: str, cfg: dict, cfg_path: Path, workdir: Path = REPO):
        self.name, self.cfg, self.cfg_path, self.workdir = name, cfg, cfg_path, workdir
        self.project = f"memo0-{name}"
        self.passphrase = secrets.token_urlsafe(24)
        self.web = httpx.Client(base_url=cfg["public_url"], timeout=120)
        self.mcp_url = f"http://127.0.0.1:{cfg['mcp_port']}/mcp"
        self.token = None
        self.session = None

    def compose(self, *args, input=None, check=True) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        if self.cfg_path != self.workdir / "memo0.toml":
            env["MEMO0_CONFIG"] = str(self.cfg_path)
        return subprocess.run(["docker", "compose", "-p", self.project, *args], cwd=self.workdir, env=env,
                              input=input, capture_output=True, text=True, check=check, timeout=1800)

    def up(self):
        self.compose("up", "-d", "--build")
        self.wait(lambda: self.web.get("/status").status_code == 200, 120)

    def down(self):
        self.compose("down", "-v", check=False)

    def wait(self, cond, timeout: float, step: float = 1.0) -> float:
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                if cond():
                    return time.time() - t0
            except (httpx.HTTPError, KeyError, ValueError):
                pass
            time.sleep(step)
        raise AssertionError(f"timeout after {timeout} s")

    def status(self) -> dict:
        return self.web.get("/status").json()

    def setup(self):
        r = self.login(self.web.post("/setup", data={"new_passphrase": self.passphrase, "llm_key": llm_key()}))
        assert r.status_code == 200, r.text
        self.wait_ready()

    def unlock(self, passphrase=None) -> httpx.Response:
        return self.login(self.web.post("/unlock", data={"passphrase": passphrase or self.passphrase}))

    def login(self, r: httpx.Response) -> httpx.Response:
        """Keep the session cookie for auth() only, so requests without auth stay anonymous."""
        if r.status_code == 200:
            self.session = r.cookies.get("memo0_session")
        self.web.cookies.clear()
        return r

    def wait_ready(self):
        def ready():
            s = self.status()
            return s["state"] == "unlocked" and s["hindsight"] == "ready"
        return self.wait(ready, 180)

    def lock(self):
        r = self.web.post("/lock", auth=self.auth())
        assert r.status_code == 200, r.text
        self.wait(lambda: self.status()["state"] == "locked", 60)

    def auth(self):
        return SessionAuth(self.session)

    def new_token(self, client: str, scopes=SCOPES) -> str:
        return self.compose("exec", "-T", "mcp", "memo0-admin", "token-add", client, *scopes).stdout.strip()

    def rpc(self, tool: str, token=None, **args) -> httpx.Response:
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
        return httpx.post(self.mcp_url, json=body, timeout=300, headers={
            "authorization": f"Bearer {token or self.token}", "accept": "application/json, text/event-stream"})

    def call(self, tool: str, **args):
        """Tool result (structured content, list results unwrapped); raises on tool errors."""
        r = self.rpc(tool, **args)
        assert r.status_code == 200, r.text
        res = r.json()["result"]
        assert not res.get("isError"), res
        sc = res.get("structuredContent")
        if sc is None:
            return res["content"]
        return sc["result"] if set(sc) == {"result"} else sc

    def upload(self, pdf: bytes, **meta) -> httpx.Response:
        return self.web.post("/upload", auth=self.auth(), data=meta,
                             files={"file": ("test.pdf", pdf, "application/pdf")})

    def logs(self) -> str:
        return self.compose("logs", "--no-color", check=False).stdout

    def sh(self, service: str, script: str, input=None) -> str:
        return self.compose("exec", "-T", service, "sh", "-c", script, input=input, check=False).stdout

    def wiki_commits(self) -> int:
        return int(self.sh("mcp", 'git -C "$MEMO0_VAULT/wiki" rev-list --count HEAD'))

    def kill_main(self, service: str):
        """Crash a service: kill every process but init inside it (docker kill counts as a manual stop)."""
        self.compose("exec", "-T", service, "sh", "-c", "kill -9 -1", check=False)


def start_instance(name: str, base_port: int) -> Stack:
    root = vault_root()
    cfg = instance_config(name, base_port, root)
    cfg["inbox_dir"].mkdir(parents=True, exist_ok=True)
    cfg_path = root / name / "memo0.toml"
    write_toml(cfg_path, cfg)
    st = Stack(name, cfg, cfg_path)
    st.down()
    st.up()
    st.setup()
    st.token = st.new_token("pytest")
    return st


@pytest.fixture(scope="session")
def inst():
    st = start_instance("test", 13110)
    yield st
    st.down()


@pytest.fixture(scope="session")
def inst2():
    st = start_instance("test2", 13120)
    yield st
    st.down()


@pytest.fixture
def unlocked(inst):
    if inst.status()["state"] != "unlocked":
        assert inst.unlock().status_code == 200
        inst.wait_ready()
    return inst


# --- test PDFs -------------------------------------------------------------------------------

def text_pdf(pages: list[str]) -> bytes:
    doc = pymupdf.open()
    for text in pages:
        doc.new_page().insert_textbox(pymupdf.Rect(60, 60, 540, 780), text, fontsize=13)
    return doc.tobytes()


def scanned_page_pdf(text_page: str, scanned_text: str) -> bytes:
    """Page 1 has a text layer; page 2 is only an image of German text (a scan)."""
    src = pymupdf.open(stream=text_pdf([scanned_text]), filetype="pdf")
    png = src[0].get_pixmap(dpi=200).tobytes("png")
    doc = pymupdf.open(stream=text_pdf([text_page]), filetype="pdf")
    page = doc.new_page()
    page.insert_image(page.rect, stream=png)
    assert not page.get_text().strip()
    return doc.tobytes()


def uid(prefix: str) -> str:
    return f"{prefix}{secrets.token_hex(4)}"


def b64d(s: str) -> bytes:
    return base64.b64decode(s)
