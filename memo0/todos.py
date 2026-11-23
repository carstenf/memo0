"""Todo tools on plain wiki pages: todos/<project>.md (context + checklist) and the index todos/offen.md (one line
per project with its open count). A done item is deleted; a project without open items is deleted together with
its index line. Every call is one wiki commit.
"""
from typing import Any

from .mcp import EDITING, WIKI, commit, editing, mcp, require, safe_path, write_file

INDEX = "todos/offen.md"
# First content of the index (manual for the owner); project lines are appended under "## Projekte".
INDEX_HEAD = """# Offene Todos – Index

## Bedienung

Todos pflegst du, indem du es Claude im Chat sagst. Claude benutzt dafür die Todo-Tools; im Browser ist das Wiki nur zum Lesen.

| Was du willst | Was du Claude sagst | Was passiert |
|---|---|---|
| Neues Todo | „Todo für memo0: Passkey testen“ | Punkt kommt auf `todos/memo0.md` (Seite wird neu angelegt, wenn es sie nicht gibt), Zähler hier +1 |
| Neues Projekt | „Neues Todo-Projekt espresso-mcp: Ziel …, erster Punkt …“ | neue Seite mit Ziel als Kontext, neue Zeile hier |
| Überblick | „Was ist offen?“ oder „Todos für memo0“ | Liste aller bzw. eines Projekts |
| Erledigt | „Passkey testen ist erledigt“ | Punkt wird gelöscht (nicht abgehakt), Zähler −1; der letzte Punkt löscht die Projektseite und ihre Zeile hier |
| Kontext ändern | „Schreib auf die memo0-Todo-Seite: …“ | Claude ändert den Text oben auf der Projektseite |

Die Zeilen unten pflegen die Tools selbst – nicht von Hand ändern. Alte Stände stehen in der git-Historie (Tabellenform vor der Umstellung: Version `29a8791faf`).

**Regel (Carsten 2026-11-12):** Jeder Todo zahlt auf ein laufendes Ziel ein und hilft jemandem konkret. Entfällt das Ziel, entfällt der Todo. Keine „Optional“- oder „später vielleicht“-Punkte.

## Projekte

"""


def page_of(project: str) -> str:
    if "/" in project or project == "offen":
        raise ValueError("project: one name without '/', not 'offen'")
    safe_path(f"todos/{project}.md")
    return f"todos/{project}.md"


def open_items(text: str) -> list[str]:
    return [line[6:] for line in text.splitlines() if line.startswith("- [ ] ")]


def set_index(project: str, n: int):
    """Set (n > 0) or drop (n == 0) the project's line in todos/offen.md; other lines stay as they are."""
    full = WIKI / INDEX
    lines = (full.read_text() if full.exists() else INDEX_HEAD).splitlines()
    new, mark = f"- [{project}]({project}.md): {n} offen", f"]({project}.md)"
    i = next((i for i, line in enumerate(lines) if mark in line), None)
    if i is None:
        lines += [new] if n else []
    elif n:
        lines[i] = new
    else:
        del lines[i]
    write_file(full, ("\n".join(lines) + "\n").encode())


@mcp.tool()
def todo_list(project: str | None = None) -> list[dict[str, Any]]:
    """Open todo items per project (all projects, or only the given one)."""
    require("wiki:r")
    pages = [page_of(project)] if project else sorted(
        f"todos/{p.name}" for p in (WIKI / "todos").glob("*.md") if p.name != "offen.md")
    return [{"project": rel[6:-3], "page": rel, "items": open_items((WIKI / rel).read_text())}
            for rel in pages if (WIKI / rel).is_file()]


@mcp.tool()
def todo_add(project: str, item: str, context: str | None = None) -> dict[str, Any]:
    """Add an open item to todos/<project>.md (created with the context line if new) and update todos/offen.md.

    Every todo serves a running goal: name it in context when you start a project page.
    """
    require("wiki:w")
    rel, item = page_of(project), " ".join(item.split())
    if not item:
        raise ValueError("empty item")
    if editing(rel, INDEX):
        return {"ok": False, "error": EDITING}
    full = WIKI / rel
    text = full.read_text() if full.is_file() else f"# {project}\n\n" + (f"{context.strip()}\n\n" if context else "")
    text = (text if text.endswith("\n") else text + "\n") + f"- [ ] {item}\n"
    write_file(full, text.encode())
    n = len(open_items(text))
    set_index(project, n)
    commit(f"todo_add {project}", rel, INDEX)
    return {"ok": True, "page": rel, "open": n}


@mcp.tool()
def todo_done(project: str, item: str) -> dict[str, Any]:
    """Delete a done item (exact text from todo_list); the last one deletes the project page and its index line."""
    require("wiki:w")
    rel = page_of(project)
    if editing(rel, INDEX):
        return {"ok": False, "error": EDITING}
    full, target = WIKI / rel, f"- [ ] {' '.join(item.split())}"
    lines = full.read_text().splitlines() if full.is_file() else []
    if target not in lines:
        raise ValueError("no such open item; todo_list shows the open items")
    lines.remove(target)
    n = len(open_items("\n".join(lines)))
    if n:
        write_file(full, ("\n".join(lines) + "\n").encode())
    else:
        full.unlink()
    set_index(project, n)
    commit(f"todo_done {project}", rel, INDEX)
    return {"ok": True, "page": rel if n else None, "open": n}
