#!/bin/sh
# Start (or resume) today's live run as a background service with the project's resource limits.
cd "$(dirname "$0")/.." || exit 1
exec systemd-run --user --slice=jobradar.slice --unit=jobradar-live --collect \
  --working-directory="$PWD" -p StandardOutput=append:"$PWD/var/log/live.log" \
  -p StandardError=append:"$PWD/var/log/live.log" "$PWD/.venv/bin/jobradar" fetch "$@"
