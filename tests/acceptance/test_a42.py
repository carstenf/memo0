"""A42 (N24): the server gives the contradiction marker rule; the report lists pages carrying a marker."""
import re

from conftest import uid
from test_acceptance import mcp_result, page, seed


def test_a42_marker_rule(unlocked):
    inst, d = unlocked, uid("a42-")
    init = mcp_result(inst, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                           "clientInfo": {"name": "a42", "version": "1"}})
    write = next(t["description"] for t in mcp_result(inst, "tools/list")["tools"] if t["name"] == "wiki_write")
    text = init["instructions"] + "\n" + write
    assert "> Widerspruch zu memo0://wiki/<other>: <one sentence>" in text, text
    assert re.search(r"(carsten|owner) decides", text.lower()) and re.search(r"remov.{0,80}marker|marker.{0,80}remov", text.lower()), text
    a, b = f"{d}/heizung-a.md", f"{d}/heizung-b.md"
    seed(inst, {a: f"> Widerspruch zu memo0://wiki/{b}: Intervall 12 statt 24 Monate.\n# Heizung A\n",
                b: f"> Widerspruch zu memo0://wiki/{a}: Intervall 24 statt 12 Monate.\n# Heizung B\n"})
    inst.call("memo0_report")
    lines = page(inst, "todos/memo0-pflege.md")["content"].lower().splitlines()
    for p, q in ((a, b), (b, a)):  # the marker item itself, not a candidate-pair line
        assert any(p in ln and f"widerspruch zu {q}" in ln for ln in lines), (p, lines)
