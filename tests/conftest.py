"""Test harness for the memo0 acceptance tests (PRD v1 section 5).

Contract the implementation must meet (all tests rely on it):
- Stack: `docker compose -p memo0-<name> up -d --build` in the repo, config from $MEMO0_CONFIG
  (default ./memo0.toml). Services `vault`, `pg`, `hindsight`, `mcp` (MCP + web), `otter`, each `init: true`.
  The tests reach docker only through the root wrapper (v1.5 r0d): `sudo -n /usr/local/sbin/memo0-test-docker
  <verb> <stack> [args]` (Stack.w); stacks test/test2/test3 on 13110/13120/13112, data under /srv/memo0-v15-test/<stack>/
  (root 0700, read only via the verbs data-sh, inbox-ls, vault-tmp-grep).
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
- MCP (port mcp_port, path /mcp and /<name>/mcp): stateless JSON-RPC, bearer token. Locked (v1.5, PRD 3.5): HTTP 200
  JSON-RPC before auth; tools/call -> isError, text "memo0 is locked - unlock here: <public_url>", structuredContent
  {"error": "locked", "unlock_url": public_url}.
- Tokens: `docker compose exec -T mcp memo0-admin token-add <client> <scope>...` prints the token (wrapper: exec).
- Inside `mcp`, $MEMO0_VAULT is the plaintext vault root and $MEMO0_VAULT/wiki the wiki git repo.
- Link scheme for documents: memo0://doc/<doc_id>.
- keys.json in data_dir: {"wraps": [{"kind": "passphrase", "salt", "n", "r", "p", "nonce", "ct"}, ...]}
  (base64 fields), ct = AES-GCM(scrypt(passphrase), vault password).
- Migration: `docker compose run --rm -v <src>:/src:ro mcp memo0-migrate /src [--dry-run]`
  prints {"pages": n, "docs": n, "facts": n} (wrapper: migrate).
Environment: MEMO0_TESTDATA (builder-side test root: toml files, A16 sources, A18 clone at a18/memo0), optional MEMO0_TEST_LLM_KEY_FILE (Hindsight LLM credential: the claude-code token,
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
WRAPPER = ["sudo", "-n", "/usr/local/sbin/memo0-test-docker"]
STACKS_ROOT = Path("/srv/memo0-v15-test")  # root 0700, owned by the wrapper


def vault_root() -> Path:
    root = os.environ.get("MEMO0_TESTDATA")
    if not root:
        pytest.exit("set MEMO0_TESTDATA to the test vault root", returncode=2)
    return Path(root)


def toml_line(k, v) -> str:
    if isinstance(v, bool):
        return f"{k} = {str(v).lower()}"
    if isinstance(v, (int, float)):
        return f"{k} = {v}"
    if isinstance(v, list):
        return f"{k} = [{', '.join(json.dumps(x) for x in v)}]"
    return f"{k} = {json.dumps(str(v))}"


def instance_config(name: str, base_port: int) -> dict:
    cfg = {
        "name": name, "data_dir": STACKS_ROOT / name / "vault", "inbox_dir": STACKS_ROOT / name / "inbox",
        "bind": "127.0.0.1", "web_port": base_port, "mcp_port": base_port + 1,
        "llm_provider": "claude-code", "llm_model": "claude-sonnet-5-5", "idle_minutes": 2, "public_url": f"http://127.0.0.1:{base_port}",
        "doc_types": ["policy", "contract", "notice", "other"],
        "consolidate_after": 10000,  # N25 hint off on the shared stacks (v1.4 tests read content[0]); A44-A47 set 3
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
    def __init__(self, name: str, cfg: dict, cfg_path: Path):
        self.name, self.cfg, self.cfg_path = name, cfg, cfg_path
        self.project = f"memo0-{name}"
        self.dir = STACKS_ROOT / name  # wrapper's copy: src/ (staged sources), memo0.toml, vault/, inbox/
        self.passphrase = secrets.token_urlsafe(24)
        self.web = httpx.Client(base_url=cfg["public_url"], timeout=120)
        self.mcp_url = f"http://127.0.0.1:{cfg['mcp_port']}/mcp"
        self.token = None
        self.session = None

    def w(self, verb: str, *args, input=None, check=True) -> subprocess.CompletedProcess:
        """One wrapper verb on this stack (bytes input -> bytes output)."""
        return subprocess.run([*WRAPPER, verb, self.name, *args], input=input, capture_output=True,
                              text=not isinstance(input, bytes), check=check, timeout=1800)

    def set_config(self):
        """Write cfg to cfg_path and hand it to the wrapper (the stack reads the wrapper's root-owned copy)."""
        write_toml(self.cfg_path, {k: v for k, v in self.cfg.items() if v is not None})
        self.w("config-set", input=self.cfg_path.read_text())

    def up(self):
        self.set_config()
        self.w("up")
        self.wait(lambda: self.web.get("/status").status_code == 200, 120)

    def down(self):
        self.w("down", check=False)

    def wipe(self):
        """down + remove the stack's images and test data (fresh vault; builder cannot delete root-owned data)."""
        self.w("wipe")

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
        return self.w("exec", "mcp", "memo0-admin", "token-add", client, *scopes).stdout.strip()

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
        sc = sc and {k: v for k, v in sc.items() if k != "notice"}  # N25 hint, not part of the tool's data
        if sc is None:
            return res["content"]
        return sc["result"] if set(sc) == {"result"} else sc

    def upload(self, pdf: bytes, **meta) -> httpx.Response:
        return self.web.post("/upload", auth=self.auth(), data=meta,
                             files={"file": ("test.pdf", pdf, "application/pdf")})

    def logs(self) -> str:
        return self.w("logs", check=False).stdout

    def sh(self, service: str, script: str, input=None) -> str:
        return self.w("exec", service, "sh", "-c", script, input=input, check=False).stdout

    def wiki_commits(self) -> int:
        return int(self.sh("mcp", 'git -C "$MEMO0_VAULT/wiki" rev-list --count HEAD'))

    def kill_main(self, service: str):
        """Crash a service: kill every process but init inside it (docker kill counts as a manual stop)."""
        self.w("exec", service, "sh", "-c", "kill -9 -1", check=False)

    def hs(self, method: str, path: str, body=None):
        """Hindsight's own answer (this stack's bank; a failed call raises ValueError, which wait() retries);
        request on stdin: sudo logs the wrapper's argv to the journal (A10)."""
        code = ("import httpx,json,sys;from memo0.config import FACT_BANK as B;m,p,b=json.load(sys.stdin);"
                "print(json.dumps(httpx.request(m,B+p,json=b,timeout=120).json()))")
        return json.loads(self.w("exec", "mcp", "python", "-c", code, input=json.dumps([method, path, body]), check=False).stdout)

    def date(self, fmt: str = "+%F", ago: int = 0) -> str:
        """Date in the stack (UTC), ago days back."""
        return self.sh("mcp", f"date -u -d '-{ago} days' '{fmt}'").strip()


def start_instance(name: str, base_port: int) -> Stack:
    cfg = instance_config(name, base_port)
    st = Stack(name, cfg, vault_root() / name / "memo0.toml")
    st.wipe()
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
def fresh():
    """Stack test2 set up anew for one v1.5 test (empty vault, counters from zero); tests/acceptance/ runs before inst2."""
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
