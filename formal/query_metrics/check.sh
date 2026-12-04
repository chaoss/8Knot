#!/bin/sh
# Model-checks _record(), _events(), and _reset_after_fork() in 8Knot/query_metrics.py.
# Exits non-zero if EventsReachAWriter or NoOrphanedLock breaks under the
# selected configuration (default: QueryMetricsRecorder.cfg). Both configs must pass.
# See
# .claude/skills/verify-query-metrics-recorder/SKILL.md for what it covers.
# Needs Java 11+ and network on first run (downloads a pinned TLC).
set -eu
here=$(cd "$(dirname "$0")" && pwd)
version=1.7.4
sha=936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88
cache=${TLA2TOOLS_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/tla2tools/$version}
mkdir -p "$cache"
cache=$(cd "$cache" && pwd)
jar=$cache/tla2tools.jar
sum() { (shasum -a 256 "$1" 2>/dev/null || sha256sum "$1") | cut -c1-64; }
if [ ! -f "$jar" ]; then
  curl -sSfL -o "$jar.tmp" "https://github.com/tlaplus/tlaplus/releases/download/v$version/tla2tools.jar"
  got=$(sum "$jar.tmp")
  [ "$got" = "$sha" ] || { rm -f "$jar.tmp"; echo "tla2tools.jar checksum mismatch: $got" >&2; exit 2; }
  mv "$jar.tmp" "$jar"
fi
got=$(sum "$jar")
[ "$got" = "$sha" ] || { echo "tla2tools.jar checksum mismatch: $got" >&2; exit 2; }
meta=$(mktemp -d)
trap 'rm -rf "$meta"' EXIT
cd "$here"
java -XX:+UseParallelGC -cp "$jar" tlc2.TLC -workers 1 -metadir "$meta" \
  -config "${1:-QueryMetricsRecorder.cfg}" QueryMetricsRecorder.tla
