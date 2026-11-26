#!/bin/sh
# Hindsight runs only while Postgres (in the vault) runs; the LLM credential (OpenAI key or Claude Code token)
# is read from the vault (config/llm_key). cc_login.py serves the Claude Code login of the web page.
K=/data/plain/config/llm_key
rm -f /ctl/cc_cmd; mkfifo -m 600 /ctl/cc_cmd
/app/api/.venv/bin/python /cc_login.py &
trap 'kill -TERM $pid 2>/dev/null; wait $pid; exit 0' TERM INT
while true; do
  until [ "$(cat /ctl/state 2>/dev/null)" = unlocked ] && [ "$(cat /ctl/pg 2>/dev/null)" = running ] \
    && grep -q " /data/plain fuse.gocryptfs " /proc/mounts && [ -s $K ]; do sleep 1; done
  key=$(cat $K)
  # listen only on the `back` address: the source address towards mcp (the only network both share)
  ip=$(/app/api/.venv/bin/python3 -c 'import socket as s; u = s.socket(2, 2); u.connect((s.gethostbyname("mcp"), 9))
print(u.getsockname()[0])') || { sleep 1; continue; }
  # start-all.sh checks health there too, else it exits after 300 s and leaves the API running without a parent
  HINDSIGHT_API_HOST=$ip HINDSIGHT_API_HEALTH_URL=http://$ip:8888/health HINDSIGHT_API_LLM_API_KEY=$key HOME=/home/hindsight \
    setpriv --reuid=hindsight --regid=hindsight --init-groups /app/start-all.sh & pid=$!
  # stop on lock, on exit, or when a new key was saved
  while [ "$(cat /ctl/state)" = unlocked ] && kill -0 $pid 2>/dev/null && [ "$(cat $K 2>/dev/null)" = "$key" ]; do sleep 1; done
  kill -TERM $pid 2>/dev/null; wait $pid; key=; sleep 1
done
