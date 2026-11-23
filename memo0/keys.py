"""Vault password wrapping (keys.json beside the ciphertext) and the vault controller client.

The vault password (base64 of 32 random bytes) is never on disk in plaintext: keys.json holds it wrapped with
AES-GCM under scrypt(passphrase) and under HKDF(WebAuthn PRF output) per registered passkey. A wrong secret fails
the GCM tag, so no WebAuthn signature check is needed.
"""
import base64
import json
import os
import time
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .config import CTL, KEYS

N, R, P = 2 ** 17, 8, 1
b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731


def _kek(passphrase: str, w: dict) -> bytes:
    return Scrypt(salt=base64.b64decode(w["salt"]), length=32, n=w["n"], r=w["r"], p=w["p"]).derive(passphrase.encode())


def _prf_kek(prf: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"memo0 passkey").derive(prf)


def _seal(kek: bytes, pw: str, **w) -> dict:
    nonce = os.urandom(12)
    return {**w, "nonce": b64(nonce), "ct": b64(AESGCM(kek).encrypt(nonce, pw.encode(), None))}


def _open(kek: bytes, w: dict) -> str | None:
    try:
        return AESGCM(kek).decrypt(base64.b64decode(w["nonce"]), base64.b64decode(w["ct"]), None).decode()
    except InvalidTag:
        return None


def write_file(full: Path, data: bytes):
    """Atomic write (tmp + rename), mode 0600; used for keys.json, the token file, the LLM key and wiki pages."""
    full.parent.mkdir(parents=True, exist_ok=True)
    tmp = full.with_name(f".{full.name}.tmp")
    tmp.touch(mode=0o600)
    tmp.write_bytes(data)
    os.replace(tmp, full)


def save(data: dict):
    write_file(KEYS, json.dumps(data).encode())


def _wraps(kind: str) -> list[dict]:
    return [w for w in json.loads(KEYS.read_text())["wraps"] if w["kind"] == kind]


def create(passphrase: str) -> tuple[str, dict]:
    """First run: new vault password and its keys.json content (wrapped under the passphrase); setup saves it last."""
    pw, w = b64(os.urandom(32)), {"kind": "passphrase", "salt": b64(os.urandom(16)), "n": N, "r": R, "p": P}
    return pw, {"prf_salt": b64(os.urandom(32)), "wraps": [_seal(_kek(passphrase, w), pw, **w)]}


def unwrap(passphrase: str) -> str | None:
    w = _wraps("passphrase")[0]
    return _open(_kek(passphrase, w), w)


def prf_salt() -> str:
    return json.loads(KEYS.read_text())["prf_salt"]


def passkeys() -> list[str]:
    return [w["cred"] for w in _wraps("passkey")] if KEYS.exists() else []


def add_passkey(passphrase: str, cred: str, prf: bytes) -> bool:
    pw = unwrap(passphrase)
    if pw is None or not cred or len(prf) < 32:
        return False
    data = json.loads(KEYS.read_text())
    data["wraps"] = [w for w in data["wraps"] if w.get("cred") != cred] + [_seal(_prf_kek(prf), pw, kind="passkey",
                                                                                  cred=cred)]
    save(data)
    return True


def unwrap_passkey(cred: str, prf: bytes) -> str | None:
    w = next((w for w in _wraps("passkey") if w["cred"] == cred), None)
    return _open(_prf_kek(prf), w) if w else None


def state() -> str:
    try:
        return (CTL / "state").read_text().strip()
    except OSError:
        return "locked"


def command(cmd: str, pw: str = "", timeout: float = 90, fifo: str = "cmd", reply: str = "reply") -> str:
    """Send one command to a controller FIFO in /ctl (vault, or cc_* for the Claude Code login) and wait for its
    reply (blocking; call from a worker thread)."""
    reply = CTL / reply
    reply.unlink(missing_ok=True)
    fd = os.open(CTL / fifo, os.O_WRONLY | os.O_NONBLOCK)  # ENXIO if the controller is not listening
    try:
        os.write(fd, f"{cmd} {pw}\n".encode())
    finally:
        os.close(fd)
    t0 = time.time()
    while time.time() - t0 < timeout:
        if reply.exists():
            return reply.read_text().strip()
        time.sleep(0.2)
    return "timeout"
