"""A41 (N24): contradiction candidates without LLM; a judged pair returns only after a page change."""
import re
import time

from conftest import uid
from test_acceptance import page, seed

REPORT = "todos/memo0-pflege.md"
PAGES = {"waermepumpe-wartung": "# Waermepumpe Wartung\n\nDie Waermepumpe im Keller wird alle 12 Monate von Klimatec gewartet.\n",
         "heizung-service": "# Heizung Service\n\nDie Waermepumpe im Keller wird alle 24 Monate von Thermoplus gewartet.\n",
         "kaffeemaschine-entkalken": "# Kaffeemaschine Entkalken\n\nDie Kaffeemaschine wird jeden Monat mit Zitronensaeure entkalkt.\n",
         "kaffeemaschine-pflege": "# Kaffeemaschine Pflege\n\nEinmal im Monat wird die Kaffeemaschine mit Zitronensaeure entkalkt.\n",
         "mondphasen": "# Mondphasen\n\nDer Vollmond kehrt etwa alle 29,5 Tage wieder.\n",
         "steuer-fristen": "# Steuer Fristen\n\nDie Steuererklaerung ist bis Ende Juli abzugeben.\n",
         "segel-knoten": "# Segel Knoten\n\nDer Palstek bildet eine feste Schlinge am Ende einer Leine.\n"}
BAD, GOOD = frozenset(list(PAGES)[:2]), frozenset(list(PAGES)[2:4])


def test_a41_contradiction_candidates(unlocked):
    inst, d = unlocked, uid("a41-")
    path = lambda k: f"{d}/{k}.md"  # noqa: E731
    seed(inst, {path(k): v for k, v in PAGES.items()})
    llm = lambda: inst.hs("GET", "/llm-requests?limit=1").get("total", 0)  # noqa: E731 (no bank yet: 0)
    inst.wait(lambda: llm() == (time.sleep(20) or llm()), 600)  # consolidations of earlier retains have finished
    calls = llm()

    def pairs() -> set:
        inst.call("memo0_report")
        lines = page(inst, REPORT)["content"].splitlines()
        paths = [set(re.findall(r"[\w./-]+\.md", ln.replace("memo0://wiki/", ""))) for ln in lines]
        assert len({frozenset(m) for m in paths if len(m) == 2}) <= 10, lines  # at most 10 pairs
        return {frozenset(k for k in PAGES if path(k) in ln) for ln in lines}
    found = pairs()
    assert BAD in found and GOOD in found, found
    assert all(len(f) < 2 or f in (BAD, GOOD) for f in found), found  # no pair of unrelated planted pages
    a, b = sorted(BAD)
    inst.call("contradiction_judged", path_a=path(a), path_b=path(b), verdict="contradiction")
    assert BAD not in pairs()
    old = page(inst, path(a))
    inst.call("wiki_write", path=path(a), content=old["content"].replace("Monate", "Monate (Stand 2026)"),
              expected_version=old["version"])
    assert BAD in pairs()
    assert llm() == calls  # no LLM call through Hindsight (memo0 has no other LLM)
