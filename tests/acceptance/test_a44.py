"""A44 (N25): the consolidation hint after consolidate_after changes; 'later' pauses it for 10 changes; counts persist."""
from conftest import uid
from test_acceptance import mark, restart_mcp

HINT = "memo0: consolidation due ("


def hinted(r) -> bool:
    c = r.json()["result"]["content"]
    return bool(c) and c[0]["type"] == "text" and c[0]["text"].startswith(HINT)


def test_a44_consolidation_hint(fresh):
    inst, d, n = fresh, uid("a44-"), [0]
    restart_mcp(inst, consolidate_after=3)
    calls = lambda: [inst.rpc("wiki_list"), inst.rpc("fact_recall", query=mark(f"A44 parcel {d}"))]  # noqa: E731

    def change(fact=False):
        n[0] += 1
        if fact:
            return inst.rpc("fact_retain", text=f"The A44 test parcel {d} number {n[0]} weighs {n[0] + 2} kg.")
        return inst.rpc("wiki_write", path=f"{d}/p{n[0]}.md", content=f"# P{n[0]}\n", confirm_new=True, confirm_new_folder=True)
    for fact in (True, False):
        assert not hinted(change(fact)) and not any(hinted(r) for r in calls())
    plain = inst.rpc("wiki_list").json()["result"]
    change(True)
    assert all(hinted(r) for r in calls())
    hint = inst.rpc("wiki_list").json()["result"]
    assert hint["structuredContent"].pop("notice").startswith(HINT), hint  # PRD 3.4 notice key (Carsten 21b)
    assert hint["structuredContent"] == plain["structuredContent"], hint
    inst.call("consolidation_answer", answer="later")
    assert not any(hinted(r) for r in calls())
    for _ in range(5):
        change()
    inst.call("memo0_report")  # memo0's own commits do not count
    restart_mcp(inst)
    assert inst.unlock().status_code == 200  # new session after the restart
    inst.lock()
    assert inst.unlock().status_code == 200
    inst.wait_ready()
    for _ in range(4):
        assert not hinted(change())
    assert not any(hinted(r) for r in calls())
    change()  # the 10th after 'later'
    assert all(hinted(r) for r in calls())
