"""A47 (N25): consolidate_at from the settings page starts the run at that time, without hint or answer."""
import re

from conftest import uid
from test_a46 import REPORT, duplicates
from test_acceptance import page, restart_mcp


def test_a47_consolidate_at(fresh):
    inst, code, d = fresh, uid("a47"), uid("a47-")
    restart_mcp(inst, consolidate_after=3)
    assert inst.unlock().status_code == 200  # new session after the restart
    form = re.search(r'<form[^>]*action="?([^" >]+)"?[^>]*>(?:(?!</form>).)*name="?consolidate_at',
                     inst.web.get("/settings", auth=inst.auth()).text, re.S)
    assert form, "no consolidate_at on the settings page"
    at = lambda v: inst.web.post(form[1], data={"consolidate_at": v}, auth=inst.auth()).status_code  # noqa: E731
    hinted = lambda: inst.rpc("wiki_list").json()["result"]["content"][0]["text"].startswith("memo0: consolidation due")  # noqa: E731
    keep, dup = duplicates(inst, code)  # 4 changes: above consolidate_after
    hhmm = inst.sh("mcp", 'date -d "+$(( $(date +%-S) > 40 ? 2 : 1 )) min" +%H:%M').strip()  # the next minute
    assert hhmm and at(hhmm) == 200
    mem = lambda i: inst.hs("GET", f"/memories/{i}")  # noqa: E731
    assert not hinted() and mem(dup)["state"] == "valid"
    inst.wait(lambda: mem(dup)["state"] == "invalidated", 200, 5)
    assert inst.sh("mcp", "date +%H:%M").strip() >= hhmm and mem(keep)["state"] == "valid"
    run = mem(dup)["invalidation_reason"].removeprefix("consolidation ")
    inst.wait(lambda: run in page(inst, REPORT)["content"], 120, 5)  # run log as in A46
    assert at("") == 200  # empty: ask as in A44
    for i in range(3):
        inst.call("wiki_write", path=f"{d}/p{i}.md", content=f"# P{i}\n", confirm_new=True, confirm_new_folder=True)
    assert hinted()
