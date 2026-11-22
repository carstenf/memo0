#!/bin/sh
# Postgres runs only while the vault is unlocked and mounted (otherwise it would write plaintext to the host).
export PGDATA=/data/plain/pg/data
trap 'kill -INT $pid 2>/dev/null; wait $pid; exit 0' TERM INT
while true; do
  echo stopped > /ctl/pg
  until [ "$(cat /ctl/state 2>/dev/null)" = unlocked ] && grep -q " /data/plain fuse.gocryptfs " /proc/mounts; do sleep 1; done
  docker-entrypoint.sh postgres -c log_min_error_statement=panic -c log_min_messages=warning & pid=$!
  until pg_isready -q -h 127.0.0.1 || ! kill -0 $pid 2>/dev/null; do sleep 0.5; done
  echo running > /ctl/pg
  while [ "$(cat /ctl/state)" = unlocked ] && kill -0 $pid 2>/dev/null; do sleep 1; done
  kill -INT $pid 2>/dev/null; wait $pid
done
