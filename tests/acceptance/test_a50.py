"""A50 (N22-N26): server texts within their limits and naming the v1.5 rules; README tool list and count."""
import re

from conftest import REPO
from test_acceptance import mcp_result

NEW = ("fact_history", "fact_confirm", "wiki_confirm", "memo0_report", "contradiction_judged", "consolidation_answer",
       "consolidation_undo")


def test_a50_texts(unlocked):
    text = mcp_result(unlocked, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                               "clientInfo": {"name": "a50", "version": "1"}})["instructions"]
    d = {t["name"]: t.get("description") or "" for t in mcp_result(unlocked, "tools/list")["tools"]}
    assert len(text) <= 3000 and all(len(v) <= 2000 for v in d.values()), (len(text), {k: len(v) for k, v in d.items()})
    assert "subject" in d["fact_retain"] and "confirm" in d["fact_retain"].lower(), d["fact_retain"]
    assert "consolidation due" in text and "todos/memo0-pflege.md" in text, text
    readme = (REPO / "README.md").read_text()
    assert all(t in readme for t in NEW), [t for t in NEW if t not in readme]
    assert re.search(rf"\b{len(d)} tools\b", readme), len(d)
