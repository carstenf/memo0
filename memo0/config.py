"""Instance config (memo0.toml, mounted at /etc/memo0.toml) and the fixed paths inside the container."""
import tomllib
from pathlib import Path

CFG = tomllib.loads(Path("/etc/memo0.toml").read_text())
DATA = Path("/data")                       # host data_dir: cipher/, plain/ (mount point), keys.json
PLAIN = DATA / "plain"                     # plaintext vault root while unlocked
KEYS = DATA / "keys.json"
CTL = Path("/ctl")                         # vault controller FIFO + state, shared with vault/pg/hindsight
INBOX = Path("/inbox")
WIKI = PLAIN / "wiki"
TOKENS = PLAIN / "config" / "tokens.json"
SETTINGS = PLAIN / "config" / "settings.json"   # owner settings from the settings page (idle_minutes), only inside the vault
LLM_KEY = PLAIN / "config" / "llm_key"           # Hindsight LLM credential (OpenAI key or Claude Code token), only inside the vault
DOC_TYPES = tuple(CFG["doc_types"])
HINDSIGHT_URL = "http://hindsight:8888"
FACT_BANK = f"{HINDSIGHT_URL}/v1/default/banks/memo0"  # one Hindsight per instance, so one fixed bank
