"""
Print a summary of src/assets/data-freshness.json and emit GitHub Actions
::warning:: annotations for stale or error-status entries.

Writes src/assets/data-health.json (read by send_newsletter.py's gate).
Sets $GITHUB_OUTPUT degraded=true|false when running in GitHub Actions.

Always exits 0 — this check is advisory. The picks scripts run regardless.

MLB keys are excluded from the degraded/stale calculation during the MLB
off-season (Nov 15 – Feb 15) to avoid false-positive gate trips.
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone

ASSETS = os.path.normpath(
    os.path.join(os.path.dirname(__file__), '..', 'src', 'assets')
)
FRESHNESS_PATH   = os.path.join(ASSETS, 'data-freshness.json')
DATA_HEALTH_PATH = os.path.join(ASSETS, 'data-health.json')

STALE_HOURS  = 48
OK_STATUSES  = {'ok', 'approximated', 'fallback_prior_season'}
MLB_KEYS     = frozenset({
    'mlb_hitters', 'mlb_lineups', 'mlb_odds', 'mlb_pitchers', 'mlb_props', 'mlb_stats',
})


def is_mlb_offseason(now: datetime = None) -> bool:
    """Nov 15 through Feb 15 inclusive is treated as the MLB off-season."""
    now = now or datetime.now(timezone.utc)
    m, d = now.month, now.day
    return (m == 11 and d >= 15) or m == 12 or m == 1 or (m == 2 and d <= 15)


def _age_str(ts_str: str, now: datetime) -> tuple[str, bool]:
    """Return (human-readable age string, is_stale bool)."""
    try:
        ts  = datetime.fromisoformat(ts_str.replace('Z', '+00:00'))
        age = now - ts
        h   = int(age.total_seconds() // 3600)
        m   = int((age.total_seconds() % 3600) // 60)
        return f'{h}h{m:02d}m', age > timedelta(hours=STALE_HOURS)
    except Exception:
        return 'unknown', False


def run(freshness_path: str = FRESHNESS_PATH,
        health_output_path: str = None) -> int:
    """Print health table, optionally write data-health.json.
    Returns the number of warnings emitted (gate uses this as the warning count)."""
    try:
        with open(freshness_path, encoding='utf-8') as f:
            data = json.load(f)
    except FileNotFoundError:
        print('::warning::data-freshness.json not found — stats job may not have run')
        _write_health({'degraded': True, 'reasons': ['data-freshness.json not found'],
                       'entries': {}, 'generatedAt': _now_iso()}, health_output_path)
        return 1
    except json.JSONDecodeError as exc:
        print(f'::error::data-freshness.json is corrupt: {exc}')
        _write_health({'degraded': True, 'reasons': [f'data-freshness.json corrupt: {exc}'],
                       'entries': {}, 'generatedAt': _now_iso()}, health_output_path)
        return 1

    now       = datetime.now(timezone.utc)
    mlb_skip  = is_mlb_offseason(now)
    warnings  = 0
    reasons:  list[str] = []
    entries:  dict      = {}

    print(f'{"Key":<30} {"Status":<24} {"Rows":>6}  {"Age":>9}')
    print('-' * 74)

    for key in sorted(data):
        entry    = data[key]
        status   = entry.get('status', 'unknown')
        rows     = entry.get('rows', 0)
        ts_str   = entry.get('timestamp', '')
        age_str, is_stale = _age_str(ts_str, now)

        is_bad  = status not in OK_STATUSES
        # MLB keys are excluded from the degraded calc during off-season
        in_offseason = mlb_skip and key in MLB_KEYS
        flag    = ''
        warn    = False

        if is_bad and not in_offseason:
            flag = '  [WARN:status]'
            warn = True
        elif is_stale and not in_offseason:
            flag = '  [WARN:stale]'
            warn = True
        elif in_offseason and (is_bad or is_stale):
            flag = '  [off-season skip]'

        print(f'{key:<30} {status:<24} {rows:>6}  {age_str:>9}{flag}')

        if warn:
            print(f'::warning::{key}: status={status}, rows={rows}, age={age_str}')
            reasons.append(f'{key}: status={status}, age={age_str}')
            warnings += 1

        entries[key] = {
            'status': status, 'rows': rows,
            'age':    age_str,
            'stale':  is_stale and not in_offseason,
        }

    print()
    ok_count = len(data) - warnings
    print(f'Data health: {ok_count} OK, {warnings} WARN (threshold: {STALE_HOURS}h)')
    if mlb_skip:
        print(f'MLB off-season: stale/status warnings suppressed for {sorted(MLB_KEYS & set(data))}')

    _write_health({
        'degraded':    warnings > 0,
        'reasons':     reasons,
        'entries':     entries,
        'generatedAt': _now_iso(),
    }, health_output_path)

    return warnings


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _write_health(health: dict, path: str | None) -> None:
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(health, f, indent=2)
        print(f'[DataHealth] Wrote {path}')
    except Exception as exc:
        print(f'[DataHealth] Could not write health file: {exc}')


def main():
    warnings = run(FRESHNESS_PATH, DATA_HEALTH_PATH)

    github_output = os.environ.get('GITHUB_OUTPUT', '')
    if github_output:
        try:
            with open(github_output, 'a', encoding='utf-8') as f:
                f.write(f'degraded={"true" if warnings > 0 else "false"}\n')
        except Exception as exc:
            print(f'[DataHealth] Could not write GITHUB_OUTPUT: {exc}')


if __name__ == '__main__':
    main()
