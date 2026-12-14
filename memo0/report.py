"""Maintenance report (PRD v1.5 N23) with contradiction candidates (N24) on the todo page todos/memo0-pflege.md.

No LLM: links, orphans, unchecked pages/facts, look-alike subjects, markers, candidate page pairs (name/heading words,
shared memo0:// targets, bge-m3 cosine with vectors cached per page version). The run changes only the report page and
todos/offen.md; its state files live in <vault>/config. Weekly while unlocked, at once at an unlock when overdue.
"""
import asyncio
import contextlib
import io
import posixpath
import re
import time
from collections import defaultdict
from itertools import combinations
from typing import Any

import anyio
import numpy as np

from . import docs, todos
from .config import CFG, PLAIN, SETTINGS, WIKI
from .keys import write_file
from .mcp import (CONSOL, EDITING, HINT, INDEX, _SUFFIX_RE, _client, _hs_req, blob_version, commit, editing, git, heading,
                  load, mcp, pages, require, safe_path, same_topic, save, words)

CHECKED, MAINT, JUDGED, VECS = (PLAIN / "config" / f for f in ("checked.json", "maintenance.json", "judged.json",
                                                               "page-vectors.npz"))
PROJECT = "memo0-pflege"
REPORT = f"todos/{PROJECT}.md"
HEAD = (f"# {PROJECT}\n\nWartungsbericht von memo0 (woechentlich, memo0_report); jeder Lauf ersetzt die Liste, "
        "behobene Punkte verschwinden.\n\n")
THRESHOLD = 0.75  # bge-m3 cosine of the synthesis parts, calibrated on A41's planted set (decisions/2026-12-13-log-builder.md)
DAY, MAX_PAIRS = 86400, 10
EXEMPT = {"todos", "vorlagen", "berichte", "studien"}  # linked by design or closed: no orphan/unchecked item
LINK = re.compile(r"memo0://(wiki|doc)/([^\s)\]>\"'`,;#]+)")
MARKER = re.compile(r"^> Widerspruch zu memo0://wiki/([^\s:]+)", re.M)
RUN = asyncio.Lock()  # one run at a time
TASKS: set = set()
RUNNING = [False]  # N25: run id of the consolidation run under way (set before its task starts)


def day(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(t))


@mcp.tool()
def wiki_confirm(path: str) -> dict[str, Any]:
    """Mark a page as checked today (content still right) without changing it; the maintenance report then does not
    list it as unchecked for 30 days."""
    require("wiki:w")
    if not safe_path(path).is_file():
        raise ValueError("page not found")
    save(CHECKED, load(CHECKED, {}) | {path: time.time()})
    return {"ok": True, "path": path, "checked": day(time.time())}


@mcp.tool()
def contradiction_judged(path_a: str, path_b: str, verdict: str) -> dict[str, Any]:
    """After reading a candidate pair from todos/memo0-pflege.md: verdict "contradiction" (marker set on both pages)
    or "fine". The pair is not proposed again until one of the two pages changes."""
    require("wiki:w")
    if verdict not in ("contradiction", "fine"):
        raise ValueError('verdict: "contradiction" or "fine"')
    a, b = sorted((path_a, path_b))
    if a == b or not (safe_path(a).is_file() and safe_path(b).is_file()):
        raise ValueError("two existing pages needed")
    versions = [blob_version((WIKI / p).read_bytes()) for p in (a, b)]
    save(JUDGED, [j for j in load(JUDGED, []) if j[:2] != [a, b]] + [[a, b, *versions, verdict]])
    return {"ok": True, "pair": [a, b], "verdict": verdict}


@mcp.tool()
async def memo0_report() -> dict[str, Any]:
    """Run the maintenance report now (memo0 runs it weekly by itself): todos/memo0-pflege.md lists broken links,
    orphan pages, pages and subject facts unchecked for 30+ days, look-alike subjects, contradiction markers and
    candidate page pairs, each with the next step. Changes nothing else."""
    require("wiki:w")
    return await run()


async def run() -> dict[str, Any]:
    async with RUN:
        try:
            facts = await valid_facts()
        except RuntimeError:  # fact store down: the wiki part still runs
            facts = None
        items = await anyio.to_thread.run_sync(find, facts)
        if editing(REPORT, todos.INDEX):
            return {"ok": False, "error": EDITING}
        changed = publish(items)  # on the event loop like the sync wiki tools, so git never runs twice at once
        save(MAINT, {"last_run": time.time()})
        return {"ok": True, "page": REPORT, "items": len(items), "changed": changed}


async def valid_facts() -> list[dict]:
    out: list[dict] = []
    while True:
        try:
            got = (await _hs_req("GET", f"/memories/list?state=valid&time_field=created_at&limit=1000&offset={len(out)}"))["items"]
        except ValueError:  # 404: no bank before the first retain
            return out
        out += got
        if len(got) < 1000:
            return [u for u in out if u.get("fact_type") != "observation"]


def links(text: str) -> set[tuple[str, str]]:
    return {(kind, target.rstrip(".:")) for kind, target in LINK.findall(text)}


def find(facts: list[dict] | None) -> list[str]:
    now, raw = time.time(), {p: (WIKI / p).read_bytes() for p in pages() if p.rsplit("/", 1)[-1] != INDEX}
    text = {p: b.decode(errors="replace") for p, b in raw.items()}
    known = {d["doc_id"] for d in docs.list_docs()}
    gone = lambda kind, t: not ((WIKI / t).is_file() if kind == "wiki" else t in known)  # noqa: E731
    out = {p: links(t) for p, t in text.items()}
    items, incoming, subjects = [], set(), defaultdict(set)
    for p, t in text.items():
        incoming |= {posixpath.normpath(posixpath.join(posixpath.dirname(p), r))
                     for r in re.findall(r"\]\(([^)\s#:]+\.md)\)", t)} | {x for k, x in out[p] if k == "wiki"}
        items += [f"{p}: link memo0://{k}/{x} points to a missing {'page' if k == 'wiki' else 'document'} - next: "
                  "correct or remove the link" for k, x in sorted(out[p]) if gone(k, x)]
        items += [f"{p}: carries a contradiction marker (Widerspruch zu {o}) - next: the owner decides which page is "
                  "right; correct the wrong page, then remove the marker on both pages" for o in MARKER.findall(t)]
    for f in facts or []:
        for k, x in sorted(links(" ".join([f.get("text") or "", *map(str, f.get("entities") or [])]))):
            if gone(k, x):
                items.append(f"fact {f['id']}: link memo0://{k}/{x} points to a missing "
                             f"{'page' if k == 'wiki' else 'document'} - next: fact_edit the link or fact_forget it")
            incoming.add(x)
        for s in (t[8:] for t in f.get("tags") or [] if t.startswith("subject:")):
            subjects[re.sub(r"s$", "", re.sub(r"\d+$", "", re.sub(r"[-_]", "", s.lower())))].add(s)
            if (seen := f.get("mentioned_at") or "")[:10] < day(now - 30 * DAY):
                items.append(f"fact {f['id']} (subject {s}): checked as of {seen[:10]}, 30+ days ago - next: ask the "
                             f"owner; still true -> fact_confirm({s}), changed -> fact_retain the new state with it")
    items += [f"subjects {', '.join(sorted(g))} look alike - next: same thing -> keep one subject (fact_retain the "
              "current fact with it, fact_forget the others); only reported" for g in subjects.values() if len(g) > 1]
    if facts is None:
        items.append("facts: not checked in this run (fact store unavailable) - next: see the settings page")
    last: dict[str, int] = {}
    for line in git("-c", "core.quotePath=false", "log", "--format=@%ct", "--name-only").splitlines():
        if line.startswith("@"):
            ct = int(line[1:])
        elif line:
            last.setdefault(line, ct)
    checked = load(CHECKED, {})
    for p in text:
        if EXEMPT & set(p.split("/")[:-1]):
            continue
        if p not in incoming:
            items.append(f"{p}: no page or fact links here (orphan) - next: link it from its topic page, or merge it "
                         "into one after the owner's OK")
        if (seen := max(last.get(p, 0), checked.get(p, 0))) < now - 30 * DAY:
            items.append(f"{p}: unchecked for 30+ days (last change or confirmation {day(seen)}) - next: read it; "
                         "still right -> wiki_confirm, else update it")
    return items + candidates(raw, text, out)


def candidates(raw: dict[str, bytes], text: dict[str, str], out: dict[str, set]) -> list[str]:
    """N24: page pairs that may cover one topic or contradict each other, best first, judged pairs left out."""
    ps = sorted(p for p in text if not {"todos", "vorlagen"} & set(p.split("/")[:-1]))
    vec = vectors({p: LINK.sub("", re.split(r"^## Verlauf\b", text[p], maxsplit=1, flags=re.M)[0]) for p in ps})
    judged = {(a, b): (va, vb) for a, b, va, vb, _ in load(JUDGED, [])}
    word = {p: words(p, heading(text[p])) for p in ps}
    found = []
    for a, b in combinations(ps, 2):
        cos = float(vec[a] @ vec[b])
        why = [w for w, hit in (("same name/heading words", same_topic(word[a], word[b])),
                                ("shared links", out[a] & out[b]), (f"similar text {cos:.2f}", cos >= THRESHOLD)) if hit]
        if why and judged.get((a, b)) != (blob_version(raw[a]), blob_version(raw[b])):
            found.append((len(why), cos, a, b, why))
    return [f"{a} and {b}: {', '.join(why)} - next: read both; one topic -> merge into one page; they disagree -> "
            "marker on both pages; then contradiction_judged" for _, _, a, b, why in sorted(found, reverse=True)[:MAX_PAIRS]]


def vectors(parts: dict[str, str]) -> dict[str, np.ndarray]:
    """bge-m3 vector per page part; cached in the vault by the part's blob version, only new parts are embedded."""
    try:
        with np.load(io.BytesIO(VECS.read_bytes())) as z:
            cache = dict(zip(z["keys"].tolist(), z["vecs"]))
    except (OSError, ValueError, KeyError):
        cache = {}
    key = {p: blob_version(t.encode()) for p, t in parts.items()}
    new = sorted({key[p]: t for p, t in parts.items() if key[p] not in cache}.items())
    for i in range(0, len(new), 8):  # small batches: a docs_search waits behind one batch at most
        cache.update(zip([k for k, _ in new[i:i + 8]], docs.embed([t for _, t in new[i:i + 8]])))
    keep = sorted(set(key.values()))
    if new or len(keep) < len(cache):
        buf = io.BytesIO()
        np.savez(buf, keys=np.array(keep, dtype=str), vecs=np.array([cache[k] for k in keep]).reshape(-1, docs.DIM))
        write_file(VECS, buf.getvalue())
    return {p: cache[key[p]] for p in parts}


def publish(items: list[str]) -> bool:
    """Replace the report page as a whole (deleted when empty) and its todos/offen.md line; one commit as memo0."""
    items = list(dict.fromkeys(" ".join(i.split()) for i in items))
    full, body = WIKI / REPORT, HEAD + "".join(f"- [ ] {i}\n" for i in items) + runlog()
    if body != HEAD and not (full.is_file() and full.read_text() == body):
        write_file(full, body.encode())
    elif body == HEAD and full.is_file():
        full.unlink()
    else:
        return False
    todos.set_index(PROJECT, len(items))
    t = _client.set("memo0")
    commit("maintenance report", REPORT, todos.INDEX)
    _client.reset(t)
    return True


def due() -> bool:
    """Last run a week ago or more; a vault without a run so far starts the week now."""
    if not (last := load(MAINT, {}).get("last_run")):
        save(MAINT, {"last_run": time.time()})
    return bool(last) and time.time() - last >= 7 * DAY


def kick():
    """Called while unlocked (idle loop, after an unlock): start the report in the background when due."""
    with contextlib.suppress(OSError):  # locked in between
        if not RUN.locked() and due():
            TASKS.add(task := asyncio.create_task(background()))
            task.add_done_callback(TASKS.discard)


async def background():
    try:
        await run()
    except Exception as e:  # e.g. locked during the run; the next check retries (no content in the log)
        print(f"memo0 report skipped: {type(e).__name__}", flush=True)


# --- N25: consolidation by amount of change (state in CONSOL: base commit, facts counter, 'later', runs) ---


def init_counter():
    """A vault without counter state starts counting now (fresh setup, first start of v1.5); after start/unlock."""
    if not (d := load(CONSOL, {})).get("base"):
        save(CONSOL, d | {"base": git("rev-parse", "HEAD").strip(), "since": time.time()})


def changes(d: dict) -> int:
    """Fact changes through tools + wiki commits since the last run not made by memo0 itself (index, sample, report)."""
    authors = git("log", "--format=%an", f"{d['base']}..HEAD").splitlines() if d.get("base") else []
    return d.get("facts", 0) + sum(a != "memo0" for a in authors)


def hint() -> str | None:
    d = load(CONSOL, {})
    if RUNNING[0] or load(SETTINGS, {}).get("consolidate_at") or (n := changes(d)) < CFG.get("consolidate_after", 50):
        return None
    if d.get("later_day") == day(time.time()) and n < d.get("later", 0) + 10:  # 'later'/'no': 10 more or tomorrow
        return None
    return (f"memo0: consolidation due ({n} changes since {day(d.get('since', 0))}) \u2013 ask the owner once: "
            "consolidate now? Answer with consolidation_answer.")


HINT[0] = hint


@mcp.tool()
async def consolidation_answer(answer: str) -> dict[str, Any]:
    """The owner's answer to "memo0: consolidation due": "yes" starts the run in the background (merges only facts
    with the same text apart from spacing/case, keeps the oldest id; wiki pages are only proposed; log and proposals
    on todos/memo0-pflege.md; undo: consolidation_undo); "later"/"no": asked again after 10 more changes or tomorrow."""
    require("facts:w")
    require("wiki:w")
    if answer not in ("yes", "later", "no"):
        raise ValueError('answer: "yes", "later" or "no"')
    if answer == "yes":
        return {"ok": True, "run_id": start(), "log": REPORT}
    save(CONSOL, (d := load(CONSOL, {})) | {"later": changes(d), "later_day": day(time.time())})
    return {"ok": True, "asked_again": "after 10 more changes or tomorrow"}


@mcp.tool()
async def consolidation_undo(run_id: str) -> dict[str, Any]:
    """Undo a consolidation run (run_id from its log on todos/memo0-pflege.md): the facts it retired are valid again.
    Refused while that run is still running."""
    require("facts:w")
    if not (r := load(CONSOL, {}).get("runs", {}).get(run_id)):
        raise ValueError("unknown run_id - see the run log on todos/memo0-pflege.md")
    if RUNNING[0] == run_id:
        raise ValueError("this consolidation run is still running - undo it after it has finished")
    for dup, _ in r["merged"]:
        await _hs_req("PATCH", f"/memories/{dup}", {"state": "valid"})
    save(CONSOL, (d := load(CONSOL, {})) | {"runs": d["runs"] | {run_id: r | {"undone": day(time.time())}}})
    return {"ok": True, "run_id": run_id, "valid_again": [dup for dup, _ in r["merged"]]}


def start() -> str:
    if RUNNING[0]:
        raise ValueError("a consolidation run is already running")
    RUNNING[0] = run_id = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    TASKS.add(task := asyncio.create_task(consolidate(run_id)))
    task.add_done_callback(TASKS.discard)
    return run_id


def scheduled():
    """Idle loop: consolidate_at (UTC, settings page) = run without asking, once the threshold is reached; checked at
    the first unlocked tick at or after that time (passed while locked: later the same day), once per day."""
    with contextlib.suppress(OSError, RuntimeError):
        at, d, today = load(SETTINGS, {}).get("consolidate_at"), load(CONSOL, {}), day(time.time())
        if at and time.strftime("%H:%M", time.gmtime()) >= at and d.get("at_day") != today and not RUNNING[0]:
            save(CONSOL, d | {"at_day": today})
            if changes(d) >= CFG.get("consolidate_after", 50):
                start()


async def consolidate(run_id: str):
    """Same text apart from whitespace and case, and same tags: the oldest fact stays, the others are retired."""
    try:
        head, n0 = git("rev-parse", "HEAD").strip(), load(CONSOL, {}).get("facts", 0)
        groups = defaultdict(list)
        for f in await valid_facts():
            if key := " ".join(_SUFFIX_RE.sub("", f.get("text") or "").split()).lower():
                groups[key, tuple(sorted(f.get("tags") or []))].append(f)
        merged = []
        log_run(run_id, merged)  # at the start and each pair before its PATCH: a stopped run stays logged and undoable
        for g in groups.values():
            *dups, keep = g  # valid_facts: newest first by created_at
            for f in dups:
                merged.append([f["id"], keep["id"]])
                log_run(run_id, merged)
                await _hs_req("PATCH", f"/memories/{f['id']}", {"state": "invalidated", "reason": f"consolidation {run_id}"})
        d = load(CONSOL, {})
        save(CONSOL, d | {"base": head, "since": time.time(), "facts": d.get("facts", 0) - n0, "later_day": None})
        await run()
    except Exception as e:  # e.g. locked during the run (no content in the log)
        print(f"memo0 consolidation {run_id} stopped: {type(e).__name__}", flush=True)
        with contextlib.suppress(Exception):  # the run log on the report page also after a stop (fails while locked)
            await run()
    finally:
        RUNNING[0] = False


def log_run(run_id: str, merged: list):
    d = load(CONSOL, {})
    save(CONSOL, d | {"runs": dict(list((d.get("runs", {}) | {run_id: {"merged": merged}}).items())[-10:])})


def runlog() -> str:
    runs = load(CONSOL, {}).get("runs", {})
    return "".join(["\n## Konsolidierung (Log)\n\n"] + [
        f"- {i}: {len(r['merged'])} doppelte Fakten stillgelegt ({', '.join(f'{a} -> {b}' for a, b in r['merged']) or '-'})"
        + (f"; rueckgaengig am {r['undone']}\n" if r.get("undone") else f"; rueckgaengig: consolidation_undo({i})\n")
        for i, r in reversed(runs.items())] if runs else [])
