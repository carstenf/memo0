#!/bin/sh
# Vault controller. Commands arrive on the FIFO /ctl/cmd as "init <pw>", "unlock <pw>" or "lock";
# the reply goes to /ctl/reply. The password only passes through the FIFO and gocryptfs' stdin.
C=/data/cipher P=/data/plain S=/ctl/state
mounted() { grep -q " $P fuse.gocryptfs " /proc/mounts; }

lock() {
  echo locking > $S
  i=0; while [ "$(cat /ctl/pg 2>/dev/null)" != stopped ] && [ $i -lt 60 ]; do sleep 0.5; i=$((i+1)); done
  i=0; until fusermount3 -u $P 2>/dev/null; do
    i=$((i+1)); [ $i -ge 10 ] && { fusermount3 -uz $P; break; }; sleep 0.5
  done
  echo locked > $S; echo locked
}

unlock() {
  mounted && { echo unlocked; return; }
  printf '%s\n' "$1" | gocryptfs -q -nosyslog -allow_other -passfile /dev/stdin $C $P >/dev/null || { echo failed; return; }
  mkdir -p $P/pg && chown 999:999 $P/pg && chmod 700 $P/pg
  echo unlocked > $S; echo unlocked
}

mkdir -p $C $P
# a mount left by a crashed container or a dead gocryptfs is detached, the state reset to locked
grep -q " $P " /proc/mounts && ! stat $P >/dev/null 2>&1 && umount -l $P
mounted && echo unlocked > $S || echo locked > $S
rm -f /ctl/cmd; mkfifo -m 600 /ctl/cmd
while true; do
  if mounted && ! stat $P >/dev/null 2>&1; then umount -l $P; echo locked > $S; fi
  mounted || [ "$(cat $S)" = locked ] || echo locked > $S
  sleep 2
done &
while true; do
  read -r cmd arg < /ctl/cmd
  case "$cmd" in
    init) [ -f $C/gocryptfs.conf ] || printf '%s\n' "$arg" | gocryptfs -init -q -nosyslog -passfile /dev/stdin $C >/dev/null
          r=$(unlock "$arg") ;;
    unlock) r=$(unlock "$arg") ;;
    lock) r=$(lock) ;;
    *) r=unknown ;;
  esac
  arg=; echo "$r" > /ctl/reply.tmp && mv /ctl/reply.tmp /ctl/reply
done &
# container stop (compose down/stop): unmount, so no dead mount stays on the host
trap 'echo locking > $S; sleep 2; fusermount3 -uz $P; echo locked > $S; exit 0' TERM INT
wait
