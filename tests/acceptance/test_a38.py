"""A38 (N22): facts without subject behave as in v1.4 (no subject, no supersede)."""
from conftest import uid
from test_acceptance import mark


def test_a38_no_subject_as_v14(unlocked):
    inst, boat = unlocked, uid("boat")
    for t in (f"The test boat {boat} is painted dark blue.", f"The test boat {boat} has a 9.9 hp outboard engine."):
        assert inst.call("fact_retain", text=t)["ok"] is True
    hits = [h for h in inst.call("fact_recall", query=mark(f"test boat {boat} colour and engine"))["results"]
            if boat in h["text"] and h["type"] != "observation"]
    assert any("blue" in h["text"] for h in hits) and any("9.9" in h["text"] for h in hits), hits
    assert not any({"subject", "checked_as_of"} & set(h) for h in hits), hits
