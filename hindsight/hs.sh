#!/bin/sh
# Hindsight runs only while Postgres (in the vault) runs; the LLM key is read from the vault (config/llm_key).
K=/data/plain/config/llm_key
trap 'kill -TERM $pid 2>/dev/null; wait $pid; exit 0' TERM INT
while true; do
  until [ "$(cat /ctl/state 2>/dev/null)" = unlocked ] && [ "$(cat /ctl/pg 2>/dev/null)" = running ] \
    && grep -q " /data/plain fuse.gocryptfs " /proc/mounts && [ -s $K ]; do sleep 1; done
  key=$(cat $K)
  HINDSIGHT_API_LLM_API_KEY=$key HOME=/home/hindsight \
    setpriv --reuid=hindsight --regid=hindsight --init-groups /app/start-all.sh & pid=$!
  # stop on lock, on exit, or when a new key was saved
  while [ "$(cat /ctl/state)" = unlocked ] && kill -0 $pid 2>/dev/null && [ "$(cat $K 2>/dev/null)" = "$key" ]; do sleep 1; done
  kill -TERM $pid 2>/dev/null; wait $pid; key=; sleep 1
done
