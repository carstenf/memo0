#!/bin/sh
# Hindsight runs only while Postgres (in the vault) runs. The LLM key comes from the Docker secret.
trap 'kill -TERM $pid 2>/dev/null; wait $pid; exit 0' TERM INT
while true; do
  until [ "$(cat /ctl/state 2>/dev/null)" = unlocked ] && [ "$(cat /ctl/pg 2>/dev/null)" = running ]; do sleep 1; done
  HINDSIGHT_API_LLM_API_KEY=$(cat /run/secrets/llm_key) HOME=/home/hindsight \
    setpriv --reuid=hindsight --regid=hindsight --init-groups /app/start-all.sh & pid=$!
  while [ "$(cat /ctl/state)" = unlocked ] && kill -0 $pid 2>/dev/null; do sleep 1; done
  kill -TERM $pid 2>/dev/null; wait $pid; sleep 1
done
