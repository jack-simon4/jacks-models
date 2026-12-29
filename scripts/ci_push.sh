#!/usr/bin/env bash
# Push HEAD to main with up to N retries.
# Exits 1 when ALL attempts fail — unlike the previous inline loop which
# exited 0 even on total failure, silently leaving the commit unpushed.
#
# Usage: bash scripts/ci_push.sh [max_attempts]
#   default max_attempts = 3

set -euo pipefail

max=${1:-3}
for attempt in $(seq 1 "$max"); do
  git fetch origin main
  git rebase origin/main
  if git push origin HEAD:main; then
    echo "Push succeeded on attempt $attempt."
    exit 0
  fi
  echo "Push attempt $attempt of $max failed."
  if [ "$attempt" -lt "$max" ]; then
    echo "Retrying in 10s…"
    sleep 10
  fi
done

echo "ERROR: All $max push attempts failed." >&2
exit 1
