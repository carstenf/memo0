"""memo0-admin token-add <client> <scope>...: prints a new MCP bearer token (only its SHA-256 is stored)."""
import hashlib
import json
import secrets
import sys

from .config import TOKENS
from .keys import write_file


def main():
    if len(sys.argv) < 4 or sys.argv[1] != "token-add":
        sys.exit(__doc__)
    token = secrets.token_urlsafe(32)
    data = json.loads(TOKENS.read_text())
    data["tokens"].append({"client": sys.argv[2], "scopes": sys.argv[3:], "sha256": hashlib.sha256(token.encode()).hexdigest()})
    write_file(TOKENS, json.dumps(data, indent=1).encode())
    print(token)
