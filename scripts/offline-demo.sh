#!/usr/bin/env bash
# DustTrace offline demo kit: the console and engine on a laptop with no network. Runbook: docs/demo.md.
#
#   scripts/offline-demo.sh snapshot          online: dump $DATABASE_URL into offline/ and save the basemap
#   scripts/offline-demo.sh start FILE        restore FILE (.dump, or .dump.enc from the Offline snapshot
#                                             workflow) into a fresh local database, build and serve the console
#   scripts/offline-demo.sh start             serve again on the database already restored (no restore)
#
# Needs, installed while online: Postgres with PostGIS running on this machine (same major version as
# production or newer) and its client tools, Node 22 with apps/web/node_modules (npm ci), Python 3.11+ with
# the engine's packages (pip install -e services/engine), and openssl for an encrypted snapshot.
#
# Settings: DEMO_DATABASE_URL (default postgresql://postgres@localhost:5432/dusttrace_demo; must name this
# machine, with any password in it), DEMO_PORT (3000), DEMO_HOST (127.0.0.1; 0.0.0.0 lets a phone on the laptop's hotspot in),
# DEMO_PASSWORD (the console password; a random one is made and kept in offline/demo.env otherwise),
# SNAPSHOT_PASSPHRASE (else openssl asks for it), PYTHON (python3).
set -euo pipefail

# Every connection goes where the URLs say: libpq's PG* settings (PGHOST, PGSERVICE ...) are dropped, for
# psql, pg_isready, the engine and the console alike.
for var in $(compgen -e); do case "$var" in PG*) unset "$var" ;; esac; done

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
KIT="$ROOT/offline"
WEB="$ROOT/apps/web"
ENGINE="$ROOT/services/engine"
DEMO_DB="${DEMO_DATABASE_URL:-postgresql://postgres@localhost:5432/dusttrace_demo}"
PORT="${DEMO_PORT:-3000}"
HOST="${DEMO_HOST:-127.0.0.1}"
PY="${PYTHON:-python3}"
STYLE=/offline/basemap/style.json
ENV_FILE="$KIT/demo.env"
BUILT="$WEB/.next/OFFLINE_DEMO"  # written after an offline build: basemap, commit and build id

say() { printf '\n== %s\n' "$*"; }
die() { printf 'offline-demo: %s\n' "$*" >&2; exit 1; }
need() { command -v "$1" >/dev/null 2>&1 || die "$1 is not installed (docs/demo.md lists what the laptop needs)"; }
engine() { (cd "$ENGINE" && "$PY" -m dusttrace "$@"); }

snapshot() {
  need pg_dump; need pg_restore; need "$PY"
  [ -n "${DATABASE_URL:-}" ] || die "set DATABASE_URL to the database to snapshot (production's session pooler URL)"
  say "Snapshot of the database (DATABASE_URL)"
  engine snapshot
  say "Basemap for the pilot wards"
  engine basemap
  say "Done. Copy offline/ and apps/web/public/offline/ with the checkout, then rehearse: scripts/offline-demo.sh start offline/<file>.dump"
}

secret() { "$PY" -c 'import secrets; print(secrets.token_urlsafe(9))'; }

start() {
  need psql; need pg_isready; need node; need npm; need "$PY"
  local dump="${1:-}"
  ! (echo > "/dev/tcp/127.0.0.1/$PORT") 2>/dev/null || die "something is already serving port $PORT (an earlier start?); stop it first"
  pg_isready -q -d "$DEMO_DB" || die "no Postgres answering at the demo database's server; start it (docs/demo.md)"
  if [ -n "$dump" ]; then
    need pg_restore
    [ -f "$dump" ] || die "no such snapshot: $dump"
    dump="$(cd "$(dirname "$dump")" && pwd)/$(basename "$dump")"
    if [[ "$dump" == *.enc ]]; then
      need openssl
      say "Decrypting $(basename "$dump")"
      local plain="${dump%.enc}"
      if [ -n "${SNAPSHOT_PASSPHRASE:-}" ]; then
        openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -pass env:SNAPSHOT_PASSPHRASE -in "$dump" -out "$plain"
      else
        openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -in "$dump" -out "$plain"
      fi
      dump="$plain"
    fi
    say "Restoring $(basename "$dump") into a fresh local database"
    engine restore "$dump" --into "$DEMO_DB"
  else
    psql "$DEMO_DB" -qAtc "select 1 from runs limit 1" >/dev/null 2>&1 \
      || die "no restored demo database yet: run scripts/offline-demo.sh start <snapshot file>"
  fi

  [ -f "$WEB/public$STYLE" ] || die "no offline basemap in apps/web/public/offline/: run 'scripts/offline-demo.sh snapshot' (or 'python -m dusttrace basemap') while online"

  # The console's password and secrets: kept across restarts in offline/demo.env, never in git.
  # (Whatever this shell had, say production's, is dropped first.)
  unset DUSTTRACE_PASSWORD PLAN_SECRET REPORT_SALT
  # shellcheck source=/dev/null
  if [ -f "$ENV_FILE" ]; then . "$ENV_FILE"; fi
  local pw="${DEMO_PASSWORD:-${DUSTTRACE_PASSWORD:-$(secret)}}" plan="${PLAN_SECRET:-$(secret)}" salt="${REPORT_SALT:-$(secret)}"
  mkdir -p "$KIT"
  (
    umask 077
    {
      echo "# Written by scripts/offline-demo.sh for the offline demo on this laptop only. Not in git."
      echo "# For the engine: source offline/demo.env && cd services/engine && python -m dusttrace run"
      printf 'export DATABASE_URL=%q\nexport DUSTTRACE_PASSWORD=%q\nexport PLAN_SECRET=%q\nexport REPORT_SALT=%q\n' \
        "$DEMO_DB" "$pw" "$plan" "$salt"
    } > "$ENV_FILE"
  )
  export DATABASE_URL="$DEMO_DB" DUSTTRACE_PASSWORD="$pw" PLAN_SECRET="$plan" REPORT_SALT="$salt"

  # Rebuild unless the build in .next is this commit's offline build (a plain `npm run build` replaces it).
  local want
  want="$STYLE $(git -C "$ROOT" rev-parse HEAD 2>/dev/null || echo unknown)"
  if [ ! -f "$BUILT" ] || [ "$(cat "$BUILT")" != "$want $(cat "$WEB/.next/BUILD_ID" 2>/dev/null)" ]; then
    say "Building the console with the offline basemap"
    (cd "$WEB" && NEXT_PUBLIC_DUSTTRACE_BASEMAP="$STYLE" NEXT_TELEMETRY_DISABLED=1 npm_config_update_notifier=false npm run build)
    echo "$want $(cat "$WEB/.next/BUILD_ID")" > "$BUILT"
  fi

  local link="localhost"
  [ "$HOST" = "0.0.0.0" ] || link="$HOST"
  say "Console: http://$link:$PORT   password: $DUSTTRACE_PASSWORD   (database: $(echo "$DEMO_DB" | sed -E 's#(//[^:/@]*):[^@/]*@#\1:***@#'))"
  echo "   Engine, in a second terminal:  source offline/demo.env && cd services/engine && python -m dusttrace run"
  echo "   Stop with Ctrl-C; 'scripts/offline-demo.sh start' serves again without restoring."
  cd "$WEB"
  PUBLIC_BASE_URL="http://$link:$PORT" NEXT_TELEMETRY_DISABLED=1 exec ./node_modules/.bin/next start -p "$PORT" -H "$HOST"
}

case "${1:-}" in
  snapshot) snapshot ;;
  start) shift; start "${1:-}" ;;
  *) sed -n '2,8p' "$0"; exit 2 ;;
esac
