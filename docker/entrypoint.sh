#!/bin/sh
# Export each mounted secret (/run/secrets/NAME) as env var NAME, so the app
# keeps using os.getenv(). Podman can also put RHEL subscription files in
# /run/secrets, so only names that are valid variable names are exported.
set -e
if [ -d /run/secrets ]; then
  for f in /run/secrets/*; do
    [ -f "$f" ] || continue
    name=$(basename "$f")
    case "$name" in ''|[0-9]*|*[!A-Z0-9_]*) continue ;; esac
    export "$name=$(cat "$f")"
  done
fi
exec "$@"
