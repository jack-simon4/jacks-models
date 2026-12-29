"""
Generate src/assets/last-updated.json with per-sport update timestamps.

Reads src/assets/data-freshness.json and writes only the sports whose
primary freshness key has an OK status (ok, approximated, fallback_prior_season).
Replaces the old one-liner in the workflow that only stored a single date string.
"""

import json
import os
from datetime import datetime, timezone

ASSETS = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'src', 'assets'))

OK_STATUSES = {'ok', 'approximated', 'fallback_prior_season'}

# Primary freshness key per sport (first key that is OK wins)
SPORT_KEYS: dict[str, list[str]] = {
    'NFL':    ['nfl_stats'],
    'NBA':    ['nba_stats'],
    'NHL':    ['nhl_stats'],
    'NCAAM':  ['ncaam_stats'],
    'NCAAF':  ['ncaaf_stats'],
    'Soccer': ['soccer_stats'],
    'MLB':    ['mlb_hitters', 'mlb_pitchers'],
}


def build(freshness: dict, now: datetime) -> dict:
    sports: dict = {}
    for sport, keys in SPORT_KEYS.items():
        for key in keys:
            entry = freshness.get(key, {})
            if entry.get('status') in OK_STATUSES:
                sports[sport] = {
                    'timestamp': entry.get('timestamp', ''),
                    'status':    entry.get('status', ''),
                    'rows':      entry.get('rows', 0),
                }
                break

    day = now.day
    return {
        'date':        now.strftime(f'%B {day}, %Y'),
        'generatedAt': now.strftime('%Y-%m-%dT%H:%M:%SZ'),
        'sports':      sports,
    }


def main() -> None:
    fresh_path = os.path.join(ASSETS, 'data-freshness.json')
    out_path   = os.path.join(ASSETS, 'last-updated.json')

    try:
        with open(fresh_path, encoding='utf-8') as f:
            freshness = json.load(f)
    except Exception as exc:
        print(f'[LastUpdated] data-freshness.json unavailable ({exc}) — writing date-only fallback.')
        freshness = {}

    now = datetime.now(timezone.utc)
    out = build(freshness, now)

    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(out, f, indent=2)
    print(f'[LastUpdated] Wrote {len(out["sports"])} sport(s) → {out_path}')


if __name__ == '__main__':
    main()
