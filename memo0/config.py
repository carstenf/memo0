"""Instance config (memo0.toml, mounted at /etc/memo0.toml) and the fixed paths inside the container."""
import os
import tomllib
from pathlib import Path

CFG = tomllib.loads(Path(os.environ.get("MEMO0_CONFIG_FILE", "/etc/memo0.toml")).read_text())
DATA = Path("/data")                       # host data_dir: cipher/, plain/ (mount point), keys.json
PLAIN = DATA / "plain"                     # plaintext vault root while unlocked
KEYS = DATA / "keys.json"
CTL = Path("/ctl")                         # vault controller FIFO + state, shared with vault/pg/hindsight
INBOX = Path("/inbox")
WIKI = PLAIN / "wiki"
TOKENS = PLAIN / "config" / "tokens.json"
LLM_KEY = PLAIN / "config" / "llm_key"           # OpenAI key for Hindsight, only inside the vault
DOC_TYPES = tuple(CFG.get("doc_types", ["policy", "contract", "agreement", "notice", "invoice", "certificate",
                                         "other"]))
HINDSIGHT_URL = "http://hindsight:8888"
