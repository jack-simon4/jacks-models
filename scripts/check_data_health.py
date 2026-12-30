"""
Print a summary of scripts/data-freshness.json and emit GitHub Actions
::warning:: annotations for any stale or error-status entries.

Always exits 0 — this check is advisory. The picks scripts run regardless;
this step just makes problems visible in the Actions log.
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone

FRESHNESS_PATH = os.path.join(os.path.dirname(__file__), 'data-freshness.json')
STALE_HOURS    = 48   # warn if the entry is older than this

OK_STATUSES = {'ok', 'approximated', 'fallback_prior_season', 'fallback_storage'}


def _age_str(entry: dict, now: datetime) -> tuple[str, bool]:
    """Return (human-readable age, is_stale) using lastSuccessAt for staleness.

    Falls back to checkedAt then legacy timestamp so old entries still work.
    Age is computed from the last time data was actually fresh, not the last
    time we checked — so stale_kept entries reveal how long ago the source
    was reachable, not just the most recent (failed) check.
    """
    ts_str = (entry.get('lastSuccessAt')
              or entry.get('checkedAt')
              or entry.get('timestamp', ''))
    try:
        ts  = datetime.fromisoformat(ts_str.replace('Z', '+00:00'))
        age = now - ts
        h   = int(age.total_seconds() // 3600)
        m   = int((age.total_seconds() % 3600) // 60)
        return f'{h}h{m:02d}m', age > timedelta(hours=STALE_HOURS)
    except Exception:
        return 'unknown', False


def run(freshness_path: str = FRESHNESS_PATH) -> int:
    """Print health table and return the number of warnings emitted."""
    try:
        with open(freshness_path, encoding='utf-8') as f:
            data = json.load(f)
    except FileNotFoundError:
        print('::warning::data-freshness.json not found — stats job may not have run')
        return 1
    except json.JSONDecodeError as exc:
        print(f'::error::data-freshness.json is corrupt: {exc}')
        return 1

    now       = datetime.now(timezone.utc)
    warnings  = 0

    print(f'{"Key":<30} {"Status":<24} {"Rows":>6}  {"Age":>9}')
    print('-' * 74)

    for key in sorted(data):
        entry    = data[key]
        status   = entry.get('status', 'unknown')
        rows     = entry.get('rows', 0)
        age_str, is_stale = _age_str(entry, now)

        is_bad   = status not in OK_STATUSES
        flag     = ''
        if is_bad:
            flag = '  [WARN:status]'
        elif is_stale:
            flag = '  [WARN:stale]'

        print(f'{key:<30} {status:<24} {rows:>6}  {age_str:>9}{flag}')

        if is_bad or is_stale:
            print(f'::warning::{key}: status={status}, rows={rows}, age={age_str}')
            warnings += 1

    print()
    ok_count = len(data) - warnings
    print(f'Data health: {ok_count} OK, {warnings} WARN (threshold: {STALE_HOURS}h)')
    return warnings


def main():
    run()   # always exit 0


if __name__ == '__main__':
    main()
