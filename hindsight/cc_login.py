"""Claude Code login for the claude-code provider, driven from the unlocked web page (iPhone Safari).

/ctl/cc_cmd (FIFO): "start" runs `claude setup-token` in a pty and writes the login URL to /ctl/cc_reply;
"code <code#state>" pastes the code, stores the printed token in the vault (config/llm_key) and replies ok, or
"failed: <last CLI lines>" with tokens and codes masked. The token goes only into the vault; the code passes only
through the FIFO. A thread keeps reading the pty so the CLI never blocks on a full terminal.
"""
import fcntl
import os
import pty
import re
import struct
import termios
import threading
import time

CLI = "/app/api/.venv/lib/python3.11/site-packages/claude_agent_sdk/_bundled/claude"
KEY = "/data/plain/config/llm_key"
CSI = rb"\x1b\[[0-9;?]*[ -/]*[@-~]"
ANSI = CSI + rb"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Za-z0-9]|\x1b[=>78]"
URL = rb"\x1b\]8;[^;]*;(https://[^\x07\x1b]+/oauth/authorize[^\x07\x1b]+)"
TOKEN = rb"sk-ant-oat[A-Za-z0-9_-]{80,500}AA"  # as NanoClaw (setup/lib/captured-token.ts): full token ends in AA
SECRET = r"sk-ant-\S+|[A-Za-z0-9_#=-]{24,}"  # tokens, code#state, PKCE values


def reply(text):
    with open("/ctl/cc_reply.tmp", "w") as f:
        f.write(text)
    os.replace("/ctl/cc_reply.tmp", "/ctl/cc_reply")


def drain(fd, out):
    while True:
        try:
            out += os.read(fd, 65536)
        except OSError:  # CLI exited (EIO) or was killed
            return


def wait_for(out, start, pattern, timeout, reader):
    t0 = time.time()
    while time.time() - t0 < timeout:
        m = re.search(pattern, re.sub(CSI, b"", bytes(out[start:])))
        if m or not reader.is_alive():
            return m and m.group(1).decode()
        time.sleep(0.5)
    return None


def find_token(out, start, timeout, reader):
    """Last token in the CLI output after CSI escapes and all bytes <= 0x20 (wrap padding, CR/LF) are removed;
    setup-token echoes partial output first, so wait until the output settles and take the last match."""
    def last():
        return ([b""] + re.findall(TOKEN, re.sub(rb"[\x00-\x20]", b"", re.sub(CSI, b"", bytes(out[start:])))))[-1]
    t0 = time.time()
    while time.time() - t0 < timeout and not last() and reader.is_alive():
        time.sleep(0.5)
    time.sleep(2)
    return last().decode() or None


def reason(raw, code):
    """Last lines the CLI printed, without escapes, secrets or the code itself."""
    text = re.sub(ANSI, b"", raw).decode(errors="replace").replace("\r", "\n")
    def mask(m):  # the CLI echoes the end of the code; plain words like "code" stay readable
        w = m.group()
        return "<code>" if w in code and not (w.isalpha() and w.islower() and len(w) < 8) else w
    text = re.sub(r"[A-Za-z0-9_#=-]{4,}", mask, text) if code else text
    lines = [re.sub(SECRET, "<masked>", l).strip(" *") for l in text.split("\n")]
    lines = ["<code>" if code and len(l) > 1 and l in code else l for l in lines]  # input echo: end of the code
    return " | ".join([l for l in lines if l.strip()][-6:])[-600:] or "no output"


def stop(pid, fd):
    os.kill(pid, 9)
    os.waitpid(pid, 0)
    os.close(fd)


pid = None
while True:
    with open("/ctl/cc_cmd") as f:
        cmd, _, arg = f.readline().strip().partition(" ")
    if cmd == "start":
        if pid:
            stop(pid, fd)
        pid, fd = pty.fork()
        if pid == 0:
            os.path.ismount("/data/plain") or os._exit(1)  # never write to the bare mount point
            os.makedirs("/data/plain/tmp/cc", exist_ok=True)
            os.environ.update(HOME="/data/plain/tmp/cc", TERM="xterm")  # CLI state only inside the vault
            os.execv(CLI, ["claude", "setup-token"])
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 4000, 0, 0))  # 0x0 pty: the CLI wraps at 80, cutting the token
        out = bytearray()
        reader = threading.Thread(target=drain, args=(fd, out), daemon=True)
        reader.start()
        reply(wait_for(out, 0, URL, 30, reader) or "failed: " + reason(bytes(out), ""))
    elif cmd == "code" and pid:
        start = len(out)
        os.write(fd, arg.encode())
        time.sleep(1)  # Enter apart from the text, else Ink may take it as part of a paste
        os.write(fd, b"\r")
        token = find_token(out, start, 60, reader)
        stored = bool(token) and os.path.ismount("/data/plain")
        if stored:
            os.umask(0o077)
            with open(KEY + ".tmp", "w") as f:
                f.write(token)
            os.replace(KEY + ".tmp", KEY)
        why = "vault not mounted" if token else reason(bytes(out[start:]), arg)
        stop(pid, fd)
        pid = token = None
        reply("ok" if stored else "failed: " + why)
