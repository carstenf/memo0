"""A39 (N22): fact_confirm and a repeated retain with subject renew checked_as_of; text and id stay."""
from conftest import uid
from test_acceptance import mark, tool_error


def test_a39_confirm(unlocked):
    inst, code = unlocked, uid("kappa")
    s, text = f"service/{code}", f"The test service {code} listens on port 4097."
    hit = lambda: next(h for h in inst.call("fact_recall", query=mark(f"port of test service {code}"))["results"]  # noqa: E731
                       if code in h["text"] and h["type"] != "observation")
    inst.call("fact_retain", text=text, subject=s)
    old = hit()
    inst.hs("PATCH", f"/memories/{old['id']}", {"mentioned_at": inst.date("+%FT%TZ", 40)})
    assert hit().get("checked_as_of") == inst.date(ago=40)
    inst.call("fact_confirm", subject=s)
    new = hit()
    assert new.get("checked_as_of") == inst.date() and (new["id"], new["text"]) == (old["id"], old["text"]), (old, new)
    res = inst.rpc("fact_retain", text=text, subject=s).json()["result"]
    assert not res.get("isError") and res["structuredContent"]["ok"] is True, res  # confirmation, not "nothing stored"
    assert "nothing stored" in tool_error(inst, "fact_retain", text="probe")  # without subject: v1.4 error
