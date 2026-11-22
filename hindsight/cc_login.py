"""Claude Code login for the claude-code provider, driven from the unlocked web page (iPhone Safari).

/ctl/cc_cmd (FIFO): "start" runs `claude setup-token` in a pty and writes the login URL to /ctl/cc_reply;
"code <code>" pastes the code, stores the printed token in the vault (config/llm_key) and replies ok|failed.
The token goes only into the vault; the code passes only through the FIFO.
"""
import os
import pty
import re
import select
import time

CLI = "/app/api/.venv/lib/python3.11/site-packages/claude_agent_sdk/_bundled/claude"
KEY = "/data/plain/config/llm_key"


def reply(text):
    with open("/ctl/cc_reply.tmp", "w") as f:
        f.write(text)
    os.replace("/ctl/cc_reply.tmp", "/ctl/cc_reply")


def read_until(fd, pattern, timeout):
    buf, t0 = b"", time.time()
    while time.time() - t0 < timeout:
        if select.select([fd], [], [], 1)[0]:
            try:
                buf += os.read(fd, 65536)
            except OSError:
                break
            m = re.search(pattern, re.sub(rb"\x1b\[[0-9;?]*[A-Za-z]", b"", buf))
            if m:
                return m.group(1).decode()
    return None


pid = fd = None
while True:
    with open("/ctl/cc_cmd") as f:
        cmd, _, arg = f.readline().strip().partition(" ")
    if cmd == "start":
        if pid:
            os.kill(pid, 9)
            os.waitpid(pid, 0)
        pid, fd = pty.fork()
        if pid == 0:
            os.environ.update(HOME="/tmp/cc", TERM="xterm", COLUMNS="4000")
            os.execv(CLI, ["claude", "setup-token"])
        reply(read_until(fd, rb"\x1b\]8;[^;]*;(https://[^\x07\x1b]+/oauth/authorize[^\x07\x1b]+)", 30) or "failed")
    elif cmd == "code" and pid:
        os.write(fd, arg.encode() + b"\r")
        token = read_until(fd, rb"(sk-ant-oat[A-Za-z0-9_-]{20,})", 60)
        stored = bool(token) and os.path.ismount("/data/plain")
        if stored:
            os.umask(0o077)
            with open(KEY + ".tmp", "w") as f:
                f.write(token)
            os.replace(KEY + ".tmp", KEY)
        os.kill(pid, 9)
        os.waitpid(pid, 0)
        pid = token = None
        reply("ok" if stored else "failed")
