"""memo0-admin token-add <client> <scope>...: prints a new MCP bearer token (only its SHA-256 is stored).
Scopes: docs:r docs:w wiki:r wiki:w facts:r facts:w (r = list/read/search; w = file, write, edit, remove)."""
import hashlib
import json
import secrets
import sys

from .config import TOKENS
from .keys import write_file

SCOPES = ("docs:r", "docs:w", "wiki:r", "wiki:w", "facts:r", "facts:w")


def main():
    if len(sys.argv) < 4 or sys.argv[1] != "token-add":
        sys.exit(__doc__)
    if bad := [s for s in sys.argv[3:] if s not in SCOPES]:
        sys.exit(f"unknown scope {' '.join(bad)}; valid: {' '.join(SCOPES)}")
    token = secrets.token_urlsafe(32)
    data = json.loads(TOKENS.read_text())
    data["tokens"].append({"client": sys.argv[2], "scopes": sys.argv[3:], "sha256": hashlib.sha256(token.encode()).hexdigest()})
    write_file(TOKENS, json.dumps(data, indent=1).encode())
    print(token)
