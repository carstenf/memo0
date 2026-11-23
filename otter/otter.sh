#!/bin/sh
# An Otter Wiki runs only while the vault is unlocked, as uid 999 (owner of the vault plaintext); all its state
# (settings with SECRET_KEY, SQLite with drafts and cache) is in the vault. Mounted under <web prefix>/wiki so
# its links carry the prefix; memo0's web proxies to it after its own session check and sets the auth headers.
U=$(sed -n 's/^public_url *= *"\(.*\)"$/\1/p' /etc/memo0.toml); U=${U%/}
M=$(echo "$U" | sed 's#^[a-z]*://[^/]*##')/wiki S=/data/plain/otter  # e.g. /memo0-test-web/wiki
export UWSGI_MOUNT="$M=otterwiki.server:app" UWSGI_MANAGE_SCRIPT_NAME=true \
  SESSION_COOKIE_PATH="$M/" SESSION_COOKIE_NAME=memo0_otter
export OTTERWIKI_REPOSITORY=/data/plain/wiki REPOSITORY=/data/plain/wiki OTTERWIKI_SETTINGS=$S/settings.cfg \
  SQLALCHEMY_DATABASE_URI=sqlite:///$S/db.sqlite SIDEBAR_CUSTOM_MENU="[{\"title\": \"Einstellungen\", \"link\": \"$U/settings\", \"icon\": \"<i class='fas fa-cog'></i>\"},
  {\"title\": \"Dokumente\", \"link\": \"$U/docs\", \"icon\": \"<i class='fas fa-file-pdf'></i>\"}]"
case "$U" in https:*) export SESSION_COOKIE_SECURE=true ;; esac
trap 'kill -TERM $pid 2>/dev/null; wait $pid; exit 0' TERM INT
while true; do
  until [ "$(cat /ctl/state 2>/dev/null)" = unlocked ] && grep -q " /data/plain fuse.gocryptfs " /proc/mounts \
    && [ -d /data/plain/wiki/.git ]; do sleep 1; done
  mkdir -p $S
  /entrypoint.sh uwsgi --ini /app/uwsgi.ini & pid=$!
  while [ "$(cat /ctl/state)" = unlocked ] && kill -0 $pid 2>/dev/null; do sleep 1; done
  kill -TERM $pid 2>/dev/null; wait $pid; sleep 1
done
