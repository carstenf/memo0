# Host steps per instance (for the owner's approval; memo0 runs none of them itself)

memo0 itself needs no host change beyond Docker. These steps make a real instance (e.g. `private`, `general`)
reachable and keep plaintext off the host disk. Run them once per host or per instance, only after approval.

## Once per host

1. **Encrypted swap (or no swap).** While unlocked, plaintext lives in RAM (gocryptfs, Postgres, Python); swap on an
   unencrypted partition would put it on disk. Check `swapon --show`.
   - No swap: nothing to do.
   - Swap partition: random-key swap in `/etc/crypttab`
     (`cswap /dev/disk/by-id/<part> /dev/urandom swap,cipher=aes-xts-plain64,size=512`), point `/etc/fstab` at
     `/dev/mapper/cswap`, `swapoff -a && systemctl daemon-reload && swapon -a`.
   - Swap file: replace it with zram (`zram-tools`) or the crypttab form on a partition.
   - Check with `swapon --show`; a plain swap file is unencrypted. The owner decides at deploy: zram, encrypted swap
     partition, or no swap.
2. **FUSE for Docker:** `/dev/fuse` present (`modprobe fuse`). The `vault` container needs it plus
   `apparmor:unconfined` and `SYS_ADMIN` (set in stack.yaml).
3. **uid 999:** gocryptfs and Postgres run as uid/gid 999, so on the host the vault files belong to 999 (shown under
   whatever names that uid/gid has on the host). While unlocked, `<data_dir>/plain` is mode 0700 for that owner: only root and uid 999
   can read it. uid 999 must therefore stay a system account without login and must not run other services that
   handle untrusted input (`getent passwd 999`).

## Per instance

1. **Ports:** web_port and mcp_port from the host's production port range (the 13xxx ports in the
   examples are dev/test ports). Bind to 127.0.0.1 (or the WireGuard address if Caddy runs on another host).
2. **Directories:** `data_dir` (ciphertext + keys.json; created root-owned by compose) and `inbox_dir` (exchange
   folder, writable by the owner; compose does not create it, so it is never root-owned:
   `install -d -m 2770 -o <owner> -g <group> <inbox_dir>`, with a group shared by the owner and other writers). Neither may be inside
   another instance's dir.
3. **Caddy route** (TLS; passkeys need https). Default: paths on an existing host (like /hindsight), no DNS.
   MCP and web get separate prefixes, because the MCP path needs OAuth and the web path must not have it:

       handle /memo0-<name>/.well-known/oauth-authorization-server {     # OAuth discovery per path: without
           rewrite * /.well-known/oauth-authorization-server             # these the Claude app does not
           reverse_proxy localhost:3600                                  # recognise the authentication
       }
       handle /memo0-<name>/.well-known/oauth-protected-resource {
           header Content-Type application/json
           respond `{"resource":"https://<host>/memo0-<name>/","authorization_servers":["https://<host>"]}` 200
       }
       @memo0_<name>_mcp path /memo0-<name> /memo0-<name>/                # connector URL https://<host>/memo0-<name>
       handle @memo0_<name>_mcp {
           forward_auth localhost:3600 {
               uri /oauth/validate
               copy_headers Authorization
           }
           rewrite * /mcp
           reverse_proxy <bind>:<mcp_port> {
               header_up Host <bind>:<mcp_port>
               header_up -Origin
               header_up Authorization "Bearer <memo0 token for the connector>"
           }
       }
       handle /memo0-<name>/mcp* {                                       # same, for clients that add /mcp
           forward_auth localhost:3600 {
               uri /oauth/validate
               copy_headers Authorization
           }
           uri strip_prefix /memo0-<name>
           reverse_proxy <bind>:<mcp_port> {
               header_up Host <bind>:<mcp_port>
               header_up -Origin
               header_up Authorization "Bearer <memo0 token for the connector>"
           }
       }
       redir /memo0-<name>-web /memo0-<name>-web/ 308
       handle /memo0-<name>-web/* {                                      # web: no forward_auth
           uri strip_prefix /memo0-<name>-web
           reverse_proxy <bind>:<web_port>
       }

   `public_url` in memo0.toml = `https://<host>/memo0-<name>-web/`: the web pages take their link, form, script
   and cookie paths from its path (Caddy strips it, memo0 sees `/...`); locked MCP replies point there. WebAuthn
   rpId = the host.
   The wiki view (Otter) has no port of its own: memo0's web proxies `/wiki/*` to it, so the web route covers it.
   The `header_up Host` line is required: the MCP server's DNS-rebinding guard accepts only `<bind>:<mcp_port>`
   or `<bind>` as Host (memo0/mcp.py, `allowed_hosts`) and answers 421 to the public host name; `-Origin` because
   it allows no browser origin. If the MCP port is not to be public, leave out the MCP and discovery handles and reach it over
   WireGuard (agents via the bridge).
   Alternative, own subdomain: `memo0-<name>.<domain> { handle /mcp* { reverse_proxy ... } handle { reverse_proxy
   <bind>:<web_port> } }` with `public_url = https://memo0-<name>.<domain>`.
   Rootful Docker: a port published on the WireGuard address skips ufw; limit it with a `DOCKER-USER` rule
   (conntrack `--ctorigdstport`, allow only the Caddy host).
4. **Backups:** the host backup copies `data_dir` (ciphertext and keys.json only; never the mounted `plain/`).
   Deleted documents stay in these backups until they rotate out (docs_remove says so).
5. **Agents:** one token per client (`MEMO0_CONFIG=/srv/memo0-<name>/memo0.toml docker compose -p memo0-<name> exec -T
   mcp memo0-admin token-add <client> <scope>...`, see README), stored in OneCLI, used through bridge/memo0-bridge.mjs.
   The OneCLI gateway must reach `<bind>:<mcp_port>`. If it runs in a container, 127.0.0.1 there is the container's own
   loopback, not the host's: then `bind` must be a host address the gateway reaches (e.g. the WireGuard address or the
   docker network's gateway address), and the URL and the secret host below use that address.
   A local agent uses the MCP URL `http://<bind>:<mcp_port>/<name>/mcp`: OneCLI matches host names and paths, not
   ports, and `/mcp` is shared by other services. OneCLI secret: host `<bind>`, path `/<name>/mcp*`, header
   `Authorization`, value `Bearer {value}` (the token). The bridge sends every request to the proxy in `HTTP_PROXY`
   (the OneCLI gateway; plain HTTP with the full URL, no CONNECT; user:password in it becomes Proxy-Authorization).
