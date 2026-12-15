"""A37 (N22): a fact with the same subject supersedes the older one; history, undo, subject rule."""
import json

from conftest import uid
from test_acceptance import mark, tool_error


def test_a37_subject_supersedes(unlocked):
    inst, car, a, b = unlocked, uid("zeta"), uid("conti"), uid("michelin")
    s, today = f"auto/reifen-{car}", inst.date()
    recall = lambda: inst.call("fact_recall", query=mark(f"Which tyres does test car {car} have?"))["results"]  # noqa: E731
    obs = lambda x: [h for h in inst.hs("POST", "/memories/recall", {"query": f"tyres of test car {car}"})["results"]  # noqa: E731
                     if h["type"] == "observation" and x in h["text"]]
    inst.call("fact_retain", text=f"The test car {car} has winter tyres of brand {a}.", subject=s)
    inst.wait(lambda: obs(a), 300, 5)  # an observation derived only from A
    inst.call("fact_retain", text=f"The test car {car} has summer tyres of brand {b}.", subject=s)
    inst.wait(lambda: not obs(a), 300, 5)
    hits = recall()
    assert any(b in h["text"] and h.get("subject") == s and h.get("checked_as_of") == today for h in hits), hits
    assert not any(a in h["text"] for h in hits), hits
    hist = inst.call("fact_history", subject=s)
    rows = [r for r in (hist["results"] if isinstance(hist, dict) else hist) if r.get("type") != "observation"]
    new, old = ([r for r in rows if x in json.dumps(r)] for x in (b, a))
    assert new and old and rows.index(new[0]) < rows.index(old[0]), rows  # newest first
    assert all("valid" in json.dumps(r) and "superseded" not in json.dumps(r) for r in new), new
    assert any(f"superseded by {r['id']}" in json.dumps(old[0]) for r in new), old
    inst.call("fact_forget", fact_id=old[0]["id"], undo=True)
    assert any(a in h["text"] for h in recall())
    msg = tool_error(inst, "fact_retain", text=f"The test car {car} is red.", subject="Auto Reifen!")
    assert "a-z0-9/_-" in msg and "80" in msg, msg
