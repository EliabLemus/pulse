#!/usr/bin/env bash
# Successful snapshot refreshes are silent; failures need an owner decision.
# Retries twice with backoff: transient network blips (e.g. 2026-11-15 16:07
# connection refused) must not page the owner.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
output=""
status=0
for attempt in 1 2 3; do
  status=0
  if output="$("$SCRIPT_DIR/run-compass-context-worker.sh" 2>&1)"; then
    exit 0
  fi
  status=$?
  [ "$attempt" -lt 3 ] && sleep $((attempt * 20))
done
printf 'Compass task snapshot refresh failed; guided DSU will fail open without ticket context:\n%s\n' "$output" >&2
exit "$status"
