"""A49 (N26): mcp logs one line per lock event with the right cause; no secret, title or content in any log."""
import re
import time

from conftest import uid
from test_acceptance import find_leaks, mark, restart_mcp

LINE = re.compile(r"memo0 vault (unlocked|locked|unlock-failed) cause=(\S+) at=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\S*\s*$", re.M)


def test_a49_lock_log(fresh):
    inst, seen, wrong, content = fresh, [], mark(uid("wrong-passphrase-")), mark(uid("A49 content "))
    got = lambda: LINE.findall(inst.w("logs", "mcp").stdout)  # noqa: E731

    def expect(*events):  # the log holds exactly the lines so far
        seen.extend(events)
        try:
            inst.wait(lambda: got() == seen, 60)
        except AssertionError:
            assert got() == seen

    def unlock():
        assert inst.unlock().status_code == 200
        inst.wait_ready()
        expect(("unlocked", "passphrase"))
    expect(("unlocked", "setup"))
    inst.call("wiki_write", path="a49/seite.md", content=content + "\n", confirm_new_folder=True)
    inst.lock()
    expect(("locked", "manual"))
    assert inst.unlock(wrong).status_code == 403
    expect(("unlock-failed", "passphrase"))
    unlock()
    inst.lock()
    expect(("locked", "manual"))
    unlock()  # without passkey again
    assert inst.web.post("/settings/idle", data={"idle_minutes": "1"}, auth=inst.auth()).status_code == 200
    time.sleep(75)  # no request of any kind
    expect(("locked", "idle"))
    unlock()
    assert inst.web.post("/settings/idle", data={"idle_minutes": "0"}, auth=inst.auth()).status_code == 200
    inst.w("stop", "vault")
    expect(("locked", "vault-stop"))
    inst.w("start", "vault")
    time.sleep(5)  # the controller FIFO is back
    unlock()
    restart_mcp(inst)
    assert [c for _, c in got()[len(seen):]] == ["mcp-stop"], got()
    assert find_leaks([inst], [inst.passphrase, wrong, inst.token, content]) == []
