"""A46 (N25): 'yes' runs the consolidation in the background: equal-text duplicates go to the oldest id; undo."""
from conftest import uid
from test_acceptance import mark, page, restart_mcp, seed

REPORT = "todos/memo0-pflege.md"


def duplicates(inst, code: str) -> tuple[str, str]:
    """Two valid facts whose text differs only in spacing and case (fact_edit); returns (oldest id, younger id)."""
    ids = []
    for t in (f"The A46 test kettle {code} holds 1.7 litres.", f"The A46 test kettle {code} was bought in Berlin."):
        inst.call("fact_retain", text=t)
        ids.append(next(h["id"] for h in inst.call("fact_recall", query=mark(t))["results"]
                        if code in h["text"] and h["type"] != "observation" and h["id"] not in ids))
    inst.call("fact_edit", fact_id=ids[0], text=f"The A46 test kettle {code} holds 1.7 litres.")
    inst.call("fact_edit", fact_id=ids[1], text=f"the  A46 TEST KETTLE {code}   holds 1.7 litres. ")
    return ids[0], ids[1]


def test_a46_consolidation_run(fresh):
    inst, code, d = fresh, uid("a46"), uid("a46-")
    restart_mcp(inst, consolidate_after=3)
    keep, dup = duplicates(inst, code)
    s = f"a46/{code}"
    inst.call("fact_retain", text=f"The A46 test boiler {code} was serviced in May.", subject=s)
    old = next(h["id"] for h in inst.call("fact_recall", query=mark(f"A46 boiler {code} serviced"))["results"] if h.get("subject") == s)
    inst.call("fact_retain", text=f"The A46 test boiler {code} was serviced in November.", subject=s)
    mem = lambda i: inst.hs("GET", f"/memories/{i}")  # noqa: E731
    sup = lambda: (mem(old)["state"], mem(old).get("invalidation_reason"))  # noqa: E731
    superseded = sup()
    assert superseded[0] == "invalidated", superseded
    pages = (f"{d}/kaffeemaschine-entkalken.md", f"{d}/kaffeemaschine-pflege.md")
    seed(inst, {pages[0]: "# Kaffeemaschine Entkalken\n\nMonatlich mit Zitronensaeure.\n",
                pages[1]: "# Kaffeemaschine Pflege\n\nEinmal im Monat mit Zitronensaeure entkalken.\n"})
    head = inst.sh("mcp", 'git -C "$MEMO0_VAULT/wiki" rev-parse HEAD').strip()
    hinted = lambda: inst.rpc("wiki_list").json()["result"]["content"][0]["text"].startswith("memo0: consolidation due")  # noqa: E731
    assert hinted()
    inst.call("consolidation_answer", answer="yes")
    inst.wait(lambda: mem(dup)["state"] == "invalidated", 300, 5)
    reason = mem(dup)["invalidation_reason"]
    assert reason.startswith("consolidation ") and mem(keep)["state"] == "valid", reason
    run = reason.split()[1]
    inst.wait(lambda: run in page(inst, REPORT)["content"], 120, 5)  # run log
    assert all(p in page(inst, REPORT)["content"] for p in pages)  # similar pages as proposal
    assert set(inst.sh("mcp", f'git -C "$MEMO0_VAULT/wiki" diff --name-only {head} HEAD').split()) <= {REPORT, "todos/offen.md"}
    assert sup() == superseded and not hinted()  # superseded fact left to N22; counter reset after the run
    inst.call("consolidation_undo", run_id=run)
    assert mem(dup)["state"] == "valid"
