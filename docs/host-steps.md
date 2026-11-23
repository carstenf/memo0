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
2. **FUSE for Docker:** `/dev/fuse` present (`modprobe fuse`). The `vault` container needs it plus
   `apparmor:unconfined` and `SYS_ADMIN` (set in stack.yaml).

## Per instance

1. **Ports:** web_port and mcp_port from a production range in MASTER.md / PORTS.md (the 13xxx ports in the
   examples are dev/test ports). Bind to 127.0.0.1 (or the WireGuard address if Caddy runs on another host).
2. **Directories:** `data_dir` (ciphertext + keys.json; created root-owned by compose) and `inbox_dir` (exchange
   folder, writable by the owner). Neither may be inside another instance's dir.
3. **Caddy route** (TLS; passkeys need https), one site per instance:

       memo0-<name>.<domain> {
           handle /mcp* {
               reverse_proxy 127.0.0.1:<mcp_port> {
                   header_up Host 127.0.0.1:<mcp_port>
               }
           }
           handle {
               reverse_proxy 127.0.0.1:<web_port>
           }
       }

   The `header_up Host` line is required: the MCP server's DNS-rebinding guard accepts only `<bind>:<mcp_port>`
   or `<bind>` as Host (memo0/mcp.py, `allowed_hosts`) and answers 421 to the public host name. If the MCP port
   is not to be public, leave out the `/mcp` handle and reach it over WireGuard (agents via the bridge).
   `public_url` in memo0.toml = `https://memo0-<name>.<domain>` (locked replies point there; secure cookie).
4. **Backups:** the host backup copies `data_dir` (ciphertext and keys.json only; never the mounted `plain/`).
   Deleted documents stay in these backups until they rotate out (docs_remove says so).
5. **Agents:** one token per client (`docker compose -p memo0-<name> exec -T mcp memo0-admin token-add <client>
   <scope>...`), stored in OneCLI, used through bridge/memo0-bridge.mjs.
