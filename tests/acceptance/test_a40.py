"""A40 (N23): memo0_report lists each seeded problem once on todos/memo0-pflege.md and changes nothing else."""
import re
import secrets
import shlex

from conftest import uid
from test_acceptance import mark, page, seed

REPORT = "todos/memo0-pflege.md"


def test_a40_maintenance_report(unlocked):
    inst, d, code = unlocked, uid("a40-"), uid("a40code")
    p = {k: f"{d}/{k}.md" for k in ("uebersicht", "reifen-wechsel", "reifen-wechsel-termine", "garten", "briefmarken",
                                    "steuer", "fahrrad")}
    garten = f"# Gartenplanung\n\nDie Tomaten stehen im Gewaechshaus, siehe memo0://wiki/{p['uebersicht']}.\n"
    old = {p["steuer"]: "# Steuerunterlagen\n\nBelege werden zehn Jahre aufbewahrt.\n",
           p["fahrrad"]: "# Fahrradschloss\n\nDas Schloss ist ein Buegelschloss.\n"}
    date = inst.date("+%FT%T", 40)  # committed 40 days ago, as an Otter edit would be
    inst.sh("mcp", f'cd "$MEMO0_VAULT/wiki" && mkdir {d} && ' + "".join(f"printf %s {shlex.quote(c)} > {k}; " for k, c in old.items())
            + f"git add -A && GIT_AUTHOR_DATE={date} GIT_COMMITTER_DATE={date} git -c user.name=seed -c user.email=s@memo0 commit -qm old")
    seed(inst, {p["uebersicht"]: "# Uebersicht\n\n" + "".join(f"- memo0://wiki/{v}\n" for k, v in p.items()
                                                                if k not in ("uebersicht", "briefmarken")),
                p["reifen-wechsel"]: "# Reifen Wechsel\n\nWinterreifen kommen im Oktober auf das Auto.\n",
                p["reifen-wechsel-termine"]: "# Reifen Wechsel Termine\n\nDie Werkstatt nimmt Termine ab September.\n",
                p["garten"]: garten.replace(".\n", f" und memo0://wiki/{d}/fehlt.md.\n"),
                p["briefmarken"]: "# Briefmarken\n\nDie Sammlung umfasst Marken aus Island.\n"})
    inst.call("wiki_confirm", path=p["fahrrad"])
    for s, x in (("auto/reifen", "van has summer"), ("auto/reifen-2", "trailer has winter")):  # look-alike subjects
        inst.call("fact_retain", text=f"The A40 test {x} tyres, code {code}.", subject=s)
    inst.call("fact_retain", text=f"The A40 contract {code} is filed at memo0://doc/doc-{secrets.token_hex(5)}.")
    inst.call("fact_retain", text=f"The A40 boiler {code} was serviced by Klimatec.", subject=f"a40/{code}")
    fid = lambda w: next(h["id"] for h in inst.call("fact_recall", query=mark(f"A40 {w} {code}"))["results"]  # noqa: E731
                         if code in h["text"] and w in h["text"] and h["type"] != "observation")
    pointer, boiler = fid("contract"), fid("boiler")
    inst.hs("PATCH", f"/memories/{boiler}", {"mentioned_at": inst.date("+%FT%TZ", 40)})
    facts = lambda: sorted((m["id"], m["text"], m["state"], m["mentioned_at"]) for s in ("valid", "invalidated")  # noqa: E731
                           for m in inst.hs("GET", f"/memories/list?limit=1000&state={s}")["items"] if m["fact_type"] != "observation")
    before, head = facts(), inst.sh("mcp", 'git -C "$MEMO0_VAULT/wiki" rev-parse HEAD').strip()
    inst.call("memo0_report")
    items = [ln for ln in page(inst, REPORT)["content"].splitlines() if ln.startswith("- [ ] ")]
    assert items and len(items) == len(set(items)), items
    for want in (p["garten"], p["briefmarken"], p["steuer"], pointer, boiler):
        assert any(want in ln for ln in items), (want, items)
    assert any(p["reifen-wechsel"] in ln and p["reifen-wechsel-termine"] in ln for ln in items), items
    assert any("auto/reifen-2" in ln and re.search(r"auto/reifen(?!-2)", ln) for ln in items), items
    assert not any(p["fahrrad"] in ln or "_index.md" in ln for ln in items), items
    changed = inst.sh("mcp", f'git -C "$MEMO0_VAULT/wiki" diff --name-only {head} HEAD').split()
    assert REPORT in changed and set(changed) <= {REPORT, "todos/offen.md"}, changed
    assert facts() == before
    inst.call("wiki_write", path=p["garten"], content=garten, expected_version=page(inst, p["garten"])["version"])
    inst.call("memo0_report")
    assert p["garten"] not in page(inst, REPORT)["content"]
