#!/usr/bin/env bash
# Push HEAD:main — skipped when not running on the main branch.
# Called by daily-update.yml after each commit step so feature branches
# can run the full workflow without accidentally writing to main.
#
# Env:  GITHUB_REF  (set automatically by GitHub Actions)
#
# Exit codes:
#   0 — pushed successfully, or skipped because not on main
#   1 — all 3 push attempts failed

set -euo pipefail

GITHUB_REF="${GITHUB_REF:-}"

if [ "$GITHUB_REF" != "refs/heads/main" ]; then
    echo "not on main - push skipped (GITHUB_REF=${GITHUB_REF:-<unset>})"
    exit 0
fi

for attempt in 1 2 3; do
    git fetch origin main
    git rebase origin/main
    git push origin HEAD:main && { echo "Push succeeded on attempt ${attempt}."; exit 0; }
    echo "Push attempt ${attempt} failed; will retry..."
    sleep 10
done

echo "::error::All 3 push attempts failed."
exit 1
