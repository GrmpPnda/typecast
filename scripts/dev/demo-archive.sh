#!/usr/bin/env bash
# Build a Typecast backup file holding only the demo content from seed-demo.py.
#
#   scripts/dev/demo-archive.sh [output.zip]
#
# Starts a throwaway backend in local mode on a scratch data directory (never
# the dev database: DATABASE_URL and TYPECAST_DATA_DIR both point into a temp
# dir), seeds it, downloads its backup, and stops it. Import the file on any
# install with Settings -> Backup -> Import: the works are added to your
# account, and no accounts or settings come with them.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
OUT="${1:-$HOME/Downloads/typecast-demo-backup.zip}"
PORT="${DEMO_PORT:-8100}"
PY="$REPO/backend/.venv/bin/python"
[ -x "$PY" ] || { echo "No backend/.venv; see README.md" >&2; exit 1; }

SCRATCH="$(mktemp -d)"
cleanup() {
  [ -n "${PID:-}" ] && kill "$PID" 2>/dev/null || true
  wait "${PID:-}" 2>/dev/null || true
  # Remove only the directory this script created.
  case "$SCRATCH" in /tmp/*|/var/folders/*|/private/var/folders/*) rm -rf -- "$SCRATCH" ;; esac
}
trap cleanup EXIT

echo "Scratch install in $SCRATCH on port $PORT"
(cd "$REPO/backend" && \
  DATABASE_URL="sqlite+aiosqlite:///$SCRATCH/typecast.db" TYPECAST_DATA_DIR="$SCRATCH" \
  TYPECAST_AUTH_MODE=local TYPECAST_LOG_LEVEL=WARNING \
  exec "$PY" -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT") > "$SCRATCH/server.log" 2>&1 &
PID=$!

for _ in $(seq 1 60); do
  curl -fsS "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1 && break
  kill -0 "$PID" 2>/dev/null || { echo "Backend exited:" >&2; tail -20 "$SCRATCH/server.log" >&2; exit 1; }
  sleep 0.5
done

python3 "$REPO/scripts/dev/seed-demo.py" --local "http://127.0.0.1:$PORT"
curl -fsS -o "$OUT" "http://127.0.0.1:$PORT/api/backup/backup"
echo "Wrote $OUT ($(du -h "$OUT" | cut -f1))"
