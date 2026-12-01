#!/usr/bin/env bash
# Stoppt die mit sprint4_start.sh gestarteten Dienste (n8n mit Strg+C im eigenen Terminal).
cd "$(dirname "$0")/.."
for pid in data/logs/*.pid; do
  [ -e "$pid" ] || continue
  kill "$(cat "$pid")" 2>/dev/null && echo "  $(basename "$pid" .pid) gestoppt"
  rm -f "$pid"
done
