"""
Standalone read-only accuracy report for NBA totals and margins (last 30 days).

Reads src/assets/nba-picks.json, filters to completed games within the last 30 days,
and prints avg predicted total vs actual total, avg predicted margin vs actual margin,
and MAE for each — split by home favorite / home underdog / no-line games.

Usage: python scripts/report_nba_totals.py
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone

ASSETS     = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'src', 'assets'))
PICKS_PATH = os.path.join(ASSETS, 'nba-picks.json')


def _pick_dt(game_time: str) -> datetime | None:
    if not game_time:
        return None
    try:
        return datetime.fromisoformat(game_time.replace('Z', '+00:00'))
    except Exception:
        return None


def _stats(games: list) -> dict | None:
    if not games:
        return None
    n = len(games)
    avg_pred_total    = sum(g['pred_total']   for g in games) / n
    avg_actual_total  = sum(g['actual_total'] for g in games) / n
    mae_total         = sum(abs(g['pred_total']  - g['actual_total'])  for g in games) / n
    avg_pred_margin   = sum(g['pred_margin']   for g in games) / n
    avg_actual_margin = sum(g['actual_margin'] for g in games) / n
    mae_margin        = sum(abs(g['pred_margin'] - g['actual_margin']) for g in games) / n
    return {
        'n':                  n,
        'avg_pred_total':     round(avg_pred_total,    1),
        'avg_actual_total':   round(avg_actual_total,  1),
        'mae_total':          round(mae_total,          1),
        'avg_pred_margin':    round(avg_pred_margin,   1),
        'avg_actual_margin':  round(avg_actual_margin, 1),
        'mae_margin':         round(mae_margin,         1),
    }


def compute_report(picks: list, cutoff: datetime) -> dict:
    """
    Filter picks to [cutoff, now] window + have actual scores, compute stats.
    Returns {'overall', 'home_fav', 'home_dog', 'no_line'} — each None if no games.

    vegasSpread convention (from CLAUDE.md): positive = home favoured.
    """
    enriched = []
    for p in picks:
        if p.get('actualHomeScore') is None or p.get('actualAwayScore') is None:
            continue
        dt = _pick_dt(p.get('gameTime', ''))
        if dt is None or dt < cutoff:
            continue
        pred_home = p.get('predictedHomeScore') or 0
        pred_away = p.get('predictedAwayScore') or 0
        enriched.append({
            'vegasSpread':   p.get('vegasSpread'),
            'pred_total':    pred_home + pred_away,
            'actual_total':  p['actualHomeScore'] + p['actualAwayScore'],
            'pred_margin':   pred_home - pred_away,
            'actual_margin': p['actualHomeScore'] - p['actualAwayScore'],
        })

    vs = lambda g: g['vegasSpread']
    return {
        'overall':  _stats(enriched),
        'home_fav': _stats([g for g in enriched if (vs(g) or 0) > 0]),
        'home_dog': _stats([g for g in enriched if (vs(g) or 0) < 0]),
        'no_line':  _stats([g for g in enriched if not vs(g)]),
    }


def _fmt(label: str, s: dict | None) -> None:
    if not s:
        print(f'{label}: no games')
        return
    n = s['n']
    print(f'{label} ({n} game{"s" if n != 1 else ""}):')
    print(f'  Totals:  avg predicted = {s["avg_pred_total"]:.1f}, '
          f'avg actual = {s["avg_actual_total"]:.1f}, '
          f'MAE = {s["mae_total"]:.1f}')
    print(f'  Margins: avg predicted = {s["avg_pred_margin"]:.1f}, '
          f'avg actual = {s["avg_actual_margin"]:.1f}, '
          f'MAE = {s["mae_margin"]:.1f}')


def print_report(report: dict) -> None:
    overall = report['overall']
    if not overall:
        print('No completed NBA games with actuals in the last 30 days.')
        return
    _fmt('Overall', overall)
    print()
    _fmt('Home Favorite (vegasSpread > 0)', report['home_fav'])
    _fmt('Home Underdog (vegasSpread < 0)', report['home_dog'])
    _fmt('No line / pick-em (vegasSpread null/0)', report['no_line'])


def main():
    try:
        with open(PICKS_PATH, encoding='utf-8') as f:
            picks = json.load(f)
    except Exception as exc:
        print(f'[report_nba_totals] Cannot load nba-picks.json: {exc}')
        sys.exit(1)

    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    report = compute_report(picks, cutoff)
    print_report(report)


if __name__ == '__main__':
    main()
