#!/usr/bin/env bash
# release-v1.5.sh - move the memo0 instances m1 and memobob from v1.4.0 to the v1.5 release, or back.
# Runs as root on the host, only after the owner's release go. Default is a dry run: it checks and prints the plan,
# changes nothing and needs no docker access.
#
#   release-v1.5.sh [--tag v1.5.0] [--src origin]            dry run (default)
#   release-v1.5.sh --apply [--tag v1.5.0] [--src origin]    back up, check out the tag, add new config keys, rebuild
#   release-v1.5.sh --rollback [--backup DIR] [--apply]      back to v1.4.0 (dd75e84) and the backed-up configs
#   options: --repo DIR (default /opt/memo0), --instance NAME=CONFIG (repeatable; default m1=/srv/m1/memo0.toml
#            memobob=/srv/memobob/memo0.toml), --backup-root DIR (default /root)
#
# What changes between v1.4.0 and v1.5: only the mcp image (memo0/*.py) and one optional config key, so as in earlier
# releases only the mcp service is rebuilt; vault, pg, hindsight, embed and otter keep running and the vault stays
# unlocked (a restart of mcp does not lock). Instances go one at a time, m1 first; the next starts only if the previous
# answers /status again.
set -euo pipefail

MODE=dry ACTION=release TAG=v1.5.0 SRC=origin REPO=/opt/memo0 BACKUP_ROOT=/root BACKUP="" V14=dd75e84
INST=()
NEW_KEYS=("consolidate_after = 50")  # v1.5 keys with their defaults (config.example.toml); the code defaults to them too
while [ $# -gt 0 ]; do
  case $1 in
    --apply) MODE=apply ;;
    --rollback) ACTION=rollback ;;
    --tag) TAG=$2; shift ;;
    --src) SRC=$2; shift ;;
    --repo) REPO=$2; shift ;;
    --instance) INST+=("$2"); shift ;;
    --backup) BACKUP=$2; shift ;;
    --backup-root) BACKUP_ROOT=$2; shift ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done
[ ${#INST[@]} -gt 0 ] || INST=(m1=/srv/m1/memo0.toml memobob=/srv/memobob/memo0.toml)

say() { printf '%s\n' "$*"; }
die() { printf 'STOP: %s\n' "$*" >&2; exit 1; }
run() { if [ "$MODE" = dry ]; then say "  would run: $*"; else say "  + $*"; "$@"; fi; }
G=(git -c safe.directory="$REPO" -C "$REPO")
g() { "${G[@]}" "$@"; }
toml() { python3 -c 'import sys,tomllib; print(tomllib.load(open(sys.argv[1],"rb")).get(sys.argv[2],""))' "$1" "$2"; }
compose() {
  local name=$1 conf=$2; shift 2
  run env MEMO0_CONFIG="$conf" docker compose -f "$REPO/compose.yaml" -p "$name" "$@"
}

check_up() {  # the instance answers /status again (vault state is printed; locked = the owner unlocks it)
  local name=$1 conf=$2 url
  url="http://$(toml "$conf" bind):$(toml "$conf" web_port)/status"
  if [ "$MODE" = dry ]; then say "  would wait up to 180 s for $url"; return; fi
  for _ in $(seq 60); do
    if s=$(curl -fsS -m 3 "$url" 2>/dev/null); then say "  $name: $url -> $s"; return; fi
    sleep 3
  done
  die "$name does not answer $url - roll back with: $0 --rollback --backup $BACKUP --apply"
}

say "memo0 $ACTION ($MODE) - repo $REPO, instances: ${INST[*]}"
[ -d "$REPO/.git" ] || die "$REPO is not a git checkout"
HEAD=$(g rev-parse HEAD)
say "current $REPO HEAD: $HEAD ($(g describe --tags --always 2>/dev/null))"
if [ -n "$(g status --porcelain --untracked-files=no)" ]; then
  [ "$MODE" = dry ] && say "WARN: $REPO has local changes" || die "$REPO has local changes"
fi
for i in "${INST[@]}"; do
  conf=${i#*=}
  [ -r "$conf" ] || die "${i%%=*}: config $conf not readable"
  say "${i%%=*}: config $conf, bind $(toml "$conf" bind), web $(toml "$conf" web_port), mcp $(toml "$conf" mcp_port)," \
      "data_dir $(toml "$conf" data_dir)"
done
[ "$MODE" = dry ] || [ "$(id -u)" = 0 ] || die "--apply needs root"

if [ "$ACTION" = rollback ]; then
  [ -n "$BACKUP" ] || BACKUP=$(ls -1d "$BACKUP_ROOT"/backup-*-memo0-v150 2>/dev/null | tail -1)
  [ -d "$BACKUP" ] || die "no backup dir (give --backup DIR)"
  say "backup: $BACKUP (recorded HEAD $(cat "$BACKUP/opt-memo0-HEAD" 2>/dev/null || echo '?'))"
  g rev-parse --verify --quiet "$V14^{commit}" >/dev/null || die "$V14 (v1.4.0) not in $REPO"
  run "${G[@]}" checkout --detach "$V14"
  for i in "${INST[@]}"; do
    name=${i%%=*} conf=${i#*=}
    [ -r "$BACKUP/$name.memo0.toml" ] || die "$BACKUP/$name.memo0.toml missing"
    run cp -p "$BACKUP/$name.memo0.toml" "$conf"
    compose "$name" "$conf" up -d --build mcp
    check_up "$name" "$conf"
  done
  [ "$MODE" = dry ] && say "dry run: nothing changed" || say "rollback done: $REPO at $V14 (v1.4.0)"
  exit 0
fi

if g ls-remote --exit-code "$SRC" "refs/tags/$TAG" >/dev/null 2>&1; then say "tag $TAG found at $SRC"
elif g rev-parse --verify --quiet "refs/tags/$TAG" >/dev/null; then say "tag $TAG already in $REPO"
elif [ "$MODE" = dry ]; then say "WARN: tag $TAG not found at $SRC nor in $REPO (push or name it before --apply)"
else die "tag $TAG not found at $SRC nor in $REPO"
fi
for i in "${INST[@]}"; do
  conf=${i#*=}
  for kv in "${NEW_KEYS[@]}"; do
    k=${kv%% *}
    if grep -qE "^$k *=" "$conf"; then say "${i%%=*}: $k already set ($(toml "$conf" "$k"))"
    else say "${i%%=*}: will add '$kv'"; fi
  done
done

BACKUP=$BACKUP_ROOT/backup-$(date -u +%Y%m%d-%H%M)-memo0-v150
say "backup to $BACKUP"
run mkdir -m 0700 -p "$BACKUP"
run sh -c "echo $HEAD > '$BACKUP/opt-memo0-HEAD'"
for i in "${INST[@]}"; do
  name=${i%%=*} conf=${i#*=}
  run cp -p "$conf" "$BACKUP/$name.memo0.toml"
  run docker image tag "$name-mcp:latest" "$name-mcp:pre-v150"
done
run "${G[@]}" fetch "$SRC" "refs/tags/$TAG:refs/tags/$TAG"
run "${G[@]}" checkout --detach "$TAG"
for i in "${INST[@]}"; do
  conf=${i#*=}
  for kv in "${NEW_KEYS[@]}"; do
    grep -qE "^${kv%% *} *=" "$conf" || run sh -c "printf '%s\n' '$kv  # v1.5 (release-v1.5.sh)' >> '$conf'"
  done
done
for i in "${INST[@]}"; do
  name=${i%%=*} conf=${i#*=}
  say "$name: rebuild mcp"
  compose "$name" "$conf" up -d --build mcp
  check_up "$name" "$conf"
done
[ "$MODE" = dry ] && say "dry run: nothing changed" && exit 0
say "release done: $REPO at $TAG; backup $BACKUP; rollback: $0 --rollback --backup $BACKUP --apply"
