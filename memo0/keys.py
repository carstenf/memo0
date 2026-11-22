"""Vault password wrapping (keys.json beside the ciphertext) and the vault controller client.

The vault password (base64 of 32 random bytes) is never on disk in plaintext: keys.json holds it wrapped with
AES-GCM under scrypt(passphrase) (and, later, under HKDF(passkey PRF output)). A wrong secret fails the GCM tag.
"""
import base64
import json
import os
import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .config import CTL, KEYS

N, R, P = 2 ** 17, 8, 1
b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731


def _kek(passphrase: str, w: dict) -> bytes:
    return Scrypt(salt=base64.b64decode(w["salt"]), length=32, n=w["n"], r=w["r"], p=w["p"]).derive(passphrase.encode())


def create(passphrase: str) -> str:
    """First run: new vault password, wrapped under the passphrase into keys.json."""
    pw = b64(os.urandom(32))
    w = {"kind": "passphrase", "salt": b64(os.urandom(16)), "n": N, "r": R, "p": P, "nonce": b64(os.urandom(12))}
    w["ct"] = b64(AESGCM(_kek(passphrase, w)).encrypt(base64.b64decode(w["nonce"]), pw.encode(), None))
    tmp = KEYS.with_suffix(".tmp")
    tmp.write_text(json.dumps({"wraps": [w]}))
    os.replace(tmp, KEYS)
    return pw


def unwrap(passphrase: str) -> str | None:
    for w in json.loads(KEYS.read_text())["wraps"]:
        if w["kind"] == "passphrase":
            try:
                return AESGCM(_kek(passphrase, w)).decrypt(base64.b64decode(w["nonce"]),
                                                           base64.b64decode(w["ct"]), None).decode()
            except InvalidTag:
                return None
    return None


def state() -> str:
    try:
        return (CTL / "state").read_text().strip()
    except OSError:
        return "locked"


def command(cmd: str, pw: str = "", timeout: float = 90) -> str:
    """Send one command to the vault controller (blocking; call from a worker thread) and wait for its reply."""
    reply = CTL / "reply"
    reply.unlink(missing_ok=True)
    fd = os.open(CTL / "cmd", os.O_WRONLY | os.O_NONBLOCK)  # ENXIO if the controller is not listening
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
