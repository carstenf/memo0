# memo0

One instance = one encrypted vault (docs, wiki, todos, facts) behind an MCP server and a small web page.
Usage rules come from the server (MCP instructions and tool descriptions). Host setup for a real instance (swap, ports, Caddy, backups): `docs/host-steps.md`.

## Start

Required before real documents go in: the host has encrypted swap or no swap (zram, an encrypted swap partition, or
none); the owner decides this at install. See `docs/host-steps.md` step 1.

    cp config.example.toml /srv/memo0-<name>/memo0.toml          # edit name, data_dir, inbox_dir, ports, public_url
    install -d -m 2770 -o <owner> -g <group> <inbox_dir>          # exchange folder, owned by you (compose does not create it)
    cd <repo root>
    MEMO0_CONFIG=/srv/memo0-<name>/memo0.toml docker compose -p memo0-<name> up -d --build

Run from the repo root; `compose.yaml` includes `stack.yaml`. Without `MEMO0_CONFIG` it reads `./memo0.toml`.
Use the same `MEMO0_CONFIG` and `-p memo0-<name>` for every later `docker compose` command of this instance (all
commands below carry both). A memo0.toml change applies after

    MEMO0_CONFIG=/srv/memo0-<name>/memo0.toml docker compose -p memo0-<name> restart mcp

(the vault stays unlocked, web sessions end); values compose uses too (`bind`, ports, `data_dir`, `inbox_dir`,
`public_url`, `llm_provider`, `llm_model`) need `up -d` (same prefix) before that restart. Exception: `idle_minutes`
has no effect once a value was saved on the settings page; that value wins (see Lock below).

## First run (Safari, `public_url`)

- The first visit asks for the passphrase. Facts need an LLM for extraction, set by `llm_provider` in memo0.toml:
  default `claude-code` with Sonnet (`llm_model = "claude-sonnet-5-5"`, a Claude Pro/Max login: press "Claude Code
  login (facts)" on the settings page, sign in, copy the code, "Save login"), or `openai`
  (`llm_model = "gpt-4o-mini"`, the OpenAI key field on the first page). Until the login or key is saved, docs,
  wiki and todos work, but the fact tools answer `fact store not set up: no LLM credential yet - ...` with the
  page and button to use (Hindsight starts only then).
- Passphrase: no length rule is enforced; use a long one. It cannot be changed. If the passphrase is lost and no
  passkey is registered, the vault cannot be opened again: the data is gone, backups included (they are ciphertext).
  `keys.json` in data_dir is needed as well; back it up with the ciphertext.
- Passkeys need https (`public_url` behind Caddy). Plain http works for the passphrase only (tests).
  Local test without a proxy: `public_url = "http://127.0.0.1:<web_port>/"`; a trailing `/` makes no difference.
- `public_url` may carry a path (`https://<host>/memo0-<name>-web/`, Caddy strips it): pages, forms and the cookie
  follow it. Caddy forms: `docs/host-steps.md`.
- Lock by hand with the Lock button on the settings page; it also locks after `idle_minutes` without requests
  (0 = no idle lock). Requests that count: web requests with a valid login session (except `/status`) and MCP calls
  with a valid token; requests without login (login page, scanners) do not. The settings page field shows the value
  in force; type minutes, press "Lock after N minutes (0 = never)". The saved value is stored in the vault, applies at
  once and wins over memo0.toml until another value is saved. The page does not show where the value comes from.
  While unlocked, the first command prints a saved value (no such file: memo0.toml's value is in force); the second
  goes back to memo0.toml's value (there is no button for it). The file holds only this saved idle value; after
  deleting it memo0.toml's value applies within 10 s, no restart.

      MEMO0_CONFIG=/srv/memo0-<name>/memo0.toml docker compose -p memo0-<name> exec -T mcp cat /data/plain/config/settings.json
      MEMO0_CONFIG=/srv/memo0-<name>/memo0.toml docker compose -p memo0-<name> exec -T mcp rm /data/plain/config/settings.json

  The vault also locks when its `vault` container stops or restarts (host reboot, `docker compose ... down`/`stop`):
  then unlock again; `idle_minutes = 0` does not prevent that. `restart mcp` does not lock.
  While locked, the web pages (`/wiki/`, `/docs`, `/settings`) answer HTTP 503 "Locked." with an Unlock link; a lock
  ends all web sessions, so unlocking logs you in again.
- After login the wiki opens (An Otter Wiki at `<public_url>/wiki/`, start page = its page index, same login). Its
  sidebar links **Einstellungen** (`<public_url>/settings`: upload, LLM login, passkey, Lock) and **Dokumente**
  (`<public_url>/docs`; each row opens the original PDF). While a page is open in the Otter editor, agents'
  `wiki_write` on it is refused until you save or cancel (or after 30 min).

## Agent tokens

    MEMO0_CONFIG=/srv/memo0-<name>/memo0.toml docker compose -p memo0-<name> exec -T mcp memo0-admin token-add <client> <scope>...

It prints the token once on stdout; it cannot be shown again. The vault must be unlocked.
Scopes: `docs:r docs:w wiki:r wiki:w facts:r facts:w` (r = list/read/search, w = file/write/edit/remove; todos use
`wiki:*`; `docs_remove` also needs `wiki:r` and `facts:r` for its holder check).
Unknown scopes are refused. There is no list or revoke command: tokens are stored by SHA-256 with their client name in
`/data/plain/config/tokens.json` inside the `mcp` container; to revoke, delete that client's entry there (unlocked).

## MCP

`POST http://<bind>:<mcp_port>/mcp` (also `/<name>/mcp`, `name` from memo0.toml; agents behind OneCLI use that
one, see `docs/host-steps.md` step 5) with `Authorization: Bearer <token>`,
`Accept: application/json, text/event-stream`, JSON-RPC; stateless (no session id). Agents normally use `node bridge/memo0-bridge.mjs <mcp url>` as a stdio MCP
server; the token is injected by the HTTP proxy (OneCLI), so the agent never sees it.
26 tools: wiki `wiki_list wiki_read wiki_search wiki_write wiki_delete wiki_confirm`; todos `todo_list todo_add
todo_done`; facts `fact_retain fact_recall fact_edit fact_forget fact_history fact_confirm`; documents `docs_list
docs_search docs_read docs_page_image docs_set_meta docs_ingest_inbox docs_remove`; maintenance (v1.5) `memo0_report
contradiction_judged consolidation_answer consolidation_undo`.
Maintenance (v1.5): weekly report on `todos/memo0-pflege.md` (also `memo0_report`). After `consolidate_after` changes
(memo0.toml, default 50: fact changes through the tools + wiki commits not made by memo0) every `tools/call` reply
starts with the text `memo0: consolidation due (...)` (also key `notice` of its structuredContent) until the owner
answers via `consolidation_answer` (`later`/`no`: again after 10 more changes or the next day). `yes` (or the time set
as "Consolidate at" on the settings page, HH:MM UTC, then without asking, once a day; locked at that time: at the
first unlock the same day) runs in the background: facts with equal text apart from spacing/case are reduced to the
oldest id (reason `consolidation <run id>`, undo `consolidation_undo`, refused while that run is still running), wiki
pages are only proposed; the run log is a section of `todos/memo0-pflege.md`. State in the vault:
`config/consolidation.json`.
Locked (v1.5): every JSON-RPC POST gets HTTP 200 before auth (the Claude connector drops the body of a non-2xx
reply): `initialize` with instructions `memo0 is locked - unlock here: <public_url>`, `tools/list` the real list,
`tools/call` `isError` with that text and `structuredContent` `{"error": "locked", "unlock_url": "<public_url>"}`,
other requests JSON-RPC error -32000 (invalid JSON -32700), notifications 202. Other HTTP methods keep the v1.4
HTTP 503 `{"error": "locked", ...}`. Through the bridge the agent gets the isError text.
Lock log: the `mcp` service prints one line per event, `memo0 vault <unlocked|locked|unlock-failed>
cause=<setup|passphrase|passkey|manual|idle|vault-stop|dead-mount|mcp-stop> at=<UTC time>` (no content or secrets;
`docker compose ... logs mcp`); `mcp-stop` gives the state mcp leaves (a restart does not lock).

## Teardown

`MEMO0_CONFIG=/srv/memo0-<name>/memo0.toml docker compose -p memo0-<name> down -v`, then remove `data_dir` with sudo (compose created it
root-owned), only while `<data_dir>/plain` is not mounted (`mountpoint <data_dir>/plain`).

## Notes

- Exchange folder (`inbox_dir`): the owner must be able to write there, so it is created by the owner (command
  above). compose does not create it: if it is missing, `up` stops with `bind source path does not exist: <inbox_dir>`.
  memo0 runs as root in its container and
  deletes the source file after filing; no extra rights are needed unless the host maps root (e.g. root-squash NFS).
- `docs_search` `score`: rank fusion (RRF, 1/(60+rank) summed over vector and keyword ranks), only for ordering,
  not a similarity; about 0.033 = top in both lists.
- Todos: `todos/offen.md` starts with a short header and `## Projekte`; the tools
  append and drop one line per project below it. After the last item of the last project only that header stays.
- While unlocked, the plaintext is mounted at `<data_dir>/plain` on the host, mode 0700, owner uid 999 (Postgres' uid);
  only root (and that uid) can read it.
- Claude Code login (`hindsight/cc_login.py` drives `claude setup-token` in a pty): the CLI wants the whole
  `code#state` as pasted; Enter goes 1 s after the code (else Ink may take it as part of the paste); the pty must be
  read all the time (a full terminal blocks the CLI); a bad code shows `OAuth error: <msg> | Press Enter to retry`
  and the CLI does not exit, so the page answers `failed: no token, start again`.
