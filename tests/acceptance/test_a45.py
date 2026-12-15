"""A45 (N25): threshold reached, locked before any call: the hint is in the first reply after unlock."""
from conftest import uid
from test_acceptance import restart_mcp


def test_a45_hint_after_unlock(fresh):
    inst, d = fresh, uid("a45-")
    restart_mcp(inst, consolidate_after=3)
    assert inst.unlock().status_code == 200  # new session after the restart
    for i in (1, 2):
        inst.call("wiki_write", path=f"{d}/p{i}.md", content=f"# P{i}\n", confirm_new=True, confirm_new_folder=True)
    inst.sh("mcp", f'cd "$MEMO0_VAULT/wiki" && echo "# P3" > {d}/p3.md && git add -A && '  # 3rd change: an Otter edit
                   'git -c user.name=owner -c user.email=o@memo0 commit -qm p3')
    inst.lock()
    assert inst.unlock().status_code == 200
    inst.wait_ready()
    c = inst.rpc("wiki_list").json()["result"]["content"]
    assert c[0]["text"].startswith("memo0: consolidation due ("), c
