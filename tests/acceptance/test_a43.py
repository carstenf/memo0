"""A43 (N23): an overdue maintenance report runs once at the first unlock, not at the second, not while locked."""
import time

from conftest import uid
from test_acceptance import page

REPORT = "todos/memo0-pflege.md"
# every date in <vault>/config/maintenance.json n days back (ISO dates and epoch seconds; n on stdin)
AGE = ("import re,sys,datetime as D;from memo0.config import PLAIN;f=PLAIN/'config'/'maintenance.json';n=int(sys.stdin.read());"
       "t=re.sub(r'\\d{4}-\\d\\d-\\d\\d',lambda m:str(D.date.fromisoformat(m[0])-D.timedelta(n)),f.read_text());"
       "f.write_text(re.sub(r'(?<![\\d.])1\\d{9}(\\.\\d+)?',lambda m:str(float(m[0])-n*86400),t))")


def test_a43_catch_up_at_unlock(unlocked):
    inst, d = unlocked, uid("a43-")
    write = lambda n: inst.call("wiki_write", path=f"{d}/{n}.md", content=f"# {n}\n\nmemo0://wiki/{d}/fehlt-{n}.md\n",  # noqa: E731
                                confirm_new=True, confirm_new_folder=True)
    git = lambda args: inst.sh("mcp", f'git -C "$MEMO0_VAULT/wiki" {args} -- {REPORT}')  # noqa: E731
    inst.call("memo0_report")
    write("eins")  # a new problem, so the next run changes the report
    inst.w("exec", "mcp", "python", "-c", AGE, input="8")  # last run 8 days ago
    inst.lock()
    t0 = int(inst.sh("mcp", "date +%s"))
    time.sleep(30)  # the idle loop runs while locked
    assert inst.unlock().status_code == 200
    inst.wait_ready()
    inst.wait(lambda: "fehlt-eins" in page(inst, REPORT)["content"], 300, 5)
    assert int(git("log -1 --format=%ct")) >= t0 + 30  # written after the unlock, not while locked
    write("zwei")
    v = page(inst, REPORT)["version"]
    inst.lock()
    assert inst.unlock().status_code == 200
    inst.wait_ready()
    time.sleep(30)
    assert page(inst, REPORT)["version"] == v and "fehlt-zwei" not in page(inst, REPORT)["content"]
    assert len(git(f"log --since=@{t0} --format=%h").split()) == 1  # one run at the first unlock
