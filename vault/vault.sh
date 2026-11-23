#!/bin/sh
# Vault controller. Commands arrive on the FIFO /ctl/cmd as "init <pw>", "unlock <pw>", "lock" or "wipe";
# the reply goes to /ctl/reply. The password only passes through the FIFO and gocryptfs' stdin (read from a pipe).
# gocryptfs runs as uid 999 (Postgres' uid), not root: as root it switches credentials for each non-root caller,
# and concurrent root callers then fail with EACCES/EPERM (seen with gocryptfs 2.3 and 2.5.1). All other callers
# are root, so every file in the vault simply belongs to 999.
C=/data/cipher P=/data/plain S=/ctl/state
mounted() { grep -q " $P fuse.gocryptfs " /proc/mounts; }
as999() { setpriv --reuid=999 --regid=999 --clear-groups "$@"; }

lock() {
  echo locking > $S
  i=0; while [ "$(cat /ctl/pg 2>/dev/null)" != stopped ] && [ $i -lt 60 ]; do sleep 0.5; i=$((i+1)); done
  i=0; until fusermount3 -u $P 2>/dev/null; do
    i=$((i+1)); [ $i -ge 10 ] && { fusermount3 -uz $P; break; }; sleep 0.5
  done
  echo locked > $S; echo locked
}

unlock() {
  mounted || printf '%s\n' "$1" | as999 gocryptfs -q -nosyslog -allow_other $C $P >/dev/null \
    || { echo failed; return; }
  chmod 700 $P && mkdir -p $P/pg && chmod 700 $P/pg  # plaintext root: only 999 (owner) and root callers
  echo unlocked > $S; echo unlocked
}

mkdir -p $C $P && chown 999:999 $C $P
mounted && echo unlocked > $S || echo locked > $S
rm -f /ctl/cmd; mkfifo -m 600 /ctl/cmd
while true; do
  # a mount left by a crashed container or a dead gocryptfs is detached, the state reset to locked
  if mounted && ! stat $P >/dev/null 2>&1; then umount -l $P; echo locked > $S; fi
  [ "$(cat $S)" = unlocked ] && ! mounted && echo locked > $S  # state first: unlock writes it after mounting
  sleep 2
done &
while true; do
  read -r cmd arg < /ctl/cmd
  case "$cmd" in
    init) if [ -f $C/gocryptfs.conf ]; then r=exists
          else printf '%s\n' "$arg" | as999 gocryptfs -init -q -nosyslog $C >/dev/null; r=$(unlock "$arg"); fi ;;
    unlock) r=$(unlock "$arg") ;;
    lock) r=$(lock) ;;
    wipe) mounted && lock >/dev/null; find $C -mindepth 1 -delete; r=wiped ;;  # only after a failed first-run setup
    *) r=unknown ;;
  esac
  arg=; echo "$r" > /ctl/reply.tmp && mv /ctl/reply.tmp /ctl/reply
done &
# container stop (compose down/stop): unmount, so no dead mount stays on the host
trap 'echo locking > $S; sleep 2; fusermount3 -uz $P; echo locked > $S; exit 0' TERM INT
wait
