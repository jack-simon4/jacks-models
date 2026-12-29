"""
Generate src/assets/nba-total-report.json — per-game over/under analysis.

For each game in nba-picks.json:
  modelTotal  = predictedHomeScore + predictedAwayScore
  vegasTotal  = overUnder from ESPN scoreboard API (upcoming and in-progress)
  totalEdge   = modelTotal - vegasTotal  (positive = lean over)
  totalPick   = "over" | "under" | null  (null when |edge| < EDGE_THRESHOLD)
  actualTotal = actualHomeScore + actualAwayScore  (completed games only)
  result      = "over" | "under" | "push" | null

accuracy block tracks historical model accuracy vs Vegas totals.
"""

import json
import os
import sys
import time
from datetime import datetime, timezone

import requests

ASSETS = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'src', 'assets'))
PICKS_PATH = os.path.join(ASSETS, 'nba-picks.json')
OUT_PATH   = os.path.join(ASSETS, 'nba-total-report.json')

EDGE_THRESHOLD = 0.5   # minimum |edge| to generate a pick


def _get(url: str) -> dict | None:
    for attempt in range(1, 4):
        try:
            r = requests.get(url, timeout=15,
                             headers={'User-Agent': 'Mozilla/5.0'})
            if r.status_code == 200:
                return r.json()
        except Exception as exc:
            print(f'  [TotalReport] attempt {attempt}: {exc}')
        if attempt < 3:
            time.sleep(3 * attempt)
    return None


def fetch_vegas_totals(date_str: str) -> dict[str, float]:
    """
    Fetch Vegas O/U totals from ESPN for one date.
    Returns {"HomeDisplayName|AwayDisplayName": overUnder, ...}
    """
    data = _get(
        'https://site.api.espn.com/apis/site/v2/sports/basketball/nba'
        f'/scoreboard?dates={date_str}'
    )
    if not data:
        return {}

    totals: dict[str, float] = {}
    for event in data.get('events', []):
        comp  = (event.get('competitions') or [{}])[0]
        odds  = (comp.get('odds') or [{}])[0]
        ou    = odds.get('overUnder')
        if ou is None:
            continue
        home_name = away_name = None
        for c in comp.get('competitors', []):
            name = c.get('team', {}).get('displayName', '')
            if c.get('homeAway') == 'home':
                home_name = name
            else:
                away_name = name
        if home_name and away_name:
            totals[f'{home_name}|{away_name}'] = float(ou)
    return totals


def _pick_date(game_time: str) -> str:
    """Return 'YYYYMMDD' from an ISO-8601 gameTime string, or '' on error."""
    if not game_time:
        return ''
    try:
        dt = datetime.fromisoformat(game_time.replace('Z', '+00:00'))
        return dt.strftime('%Y%m%d')
    except Exception:
        return ''


def build_report(picks: list, totals_by_date: dict) -> dict:
    games: list[dict] = []
    completed: list[dict] = []

    for p in picks:
        pred_home = p.get('predictedHomeScore') or 0
        pred_away = p.get('predictedAwayScore') or 0
        model_total = round(pred_home + pred_away, 1)

        date_str    = _pick_date(p.get('gameTime', ''))
        match_key   = f"{p.get('homeTeam', '')}|{p.get('awayTeam', '')}"
        totals      = totals_by_date.get(date_str, {})
        vegas_total = totals.get(match_key)

        if vegas_total is not None:
            edge       = round(model_total - vegas_total, 1)
            total_pick = ('over' if edge > 0 else 'under') if abs(edge) >= EDGE_THRESHOLD else None
        else:
            edge       = None
            total_pick = None

        act_home = p.get('actualHomeScore')
        act_away = p.get('actualAwayScore')
        act_total = None
        result    = None

        if act_home is not None and act_away is not None:
            act_total = act_home + act_away
            if vegas_total is not None:
                if act_total > vegas_total:
                    result = 'over'
                elif act_total < vegas_total:
                    result = 'under'
                else:
                    result = 'push'
            completed.append({
                'modelTotal': model_total,
                'actualTotal': act_total,
                'vegasTotal':  vegas_total,
                'pick':        total_pick,
                'result':      result,
            })

        games.append({
            'homeTeam':    p.get('homeTeam'),
            'awayTeam':    p.get('awayTeam'),
            'gameTime':    p.get('gameTime'),
            'modelTotal':  model_total,
            'vegasTotal':  vegas_total,
            'totalEdge':   edge,
            'totalPick':   total_pick,
            'actualTotal': act_total,
            'result':      result,
        })

    # Best bets first (largest absolute edge)
    games.sort(key=lambda g: abs(g.get('totalEdge') or 0), reverse=True)

    # Historical accuracy (only games with both a Vegas line and a pick)
    accuracy = None
    if completed:
        with_line = [g for g in completed if g['vegasTotal'] is not None]
        if with_line:
            mae          = sum(abs(g['modelTotal'] - g['actualTotal']) for g in completed) / len(completed)
            with_pick    = [g for g in with_line if g['pick'] is not None]
            correct      = sum(1 for g in with_pick if g['pick'] == g['result'])
            accuracy = {
                'gamesCompleted': len(completed),
                'mae':            round(mae, 2),
                'correct':        correct,
                'totalPicks':     len(with_pick),
                'accuracy':       round(correct / len(with_pick), 3) if with_pick else None,
            }

    return {
        'generatedAt': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'games':       games,
        'accuracy':    accuracy,
    }


def main():
    try:
        with open(PICKS_PATH, encoding='utf-8') as f:
            picks = json.load(f)
    except Exception as exc:
        print(f'[TotalReport] Cannot load nba-picks.json: {exc}')
        sys.exit(0)

    if not picks:
        print('[TotalReport] No picks — writing empty report.')
        empty = {'generatedAt': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                 'games': [], 'accuracy': None}
        with open(OUT_PATH, 'w', encoding='utf-8') as f:
            json.dump(empty, f, indent=2)
        return

    # Collect unique dates from picks
    dates = sorted({_pick_date(p.get('gameTime', '')) for p in picks if p.get('gameTime')})

    # Fetch Vegas totals per date
    totals_by_date: dict[str, dict] = {}
    for d in dates:
        totals_by_date[d] = fetch_vegas_totals(d)
        time.sleep(0.3)

    report = build_report(picks, totals_by_date)

    with open(OUT_PATH, 'w', encoding='utf-8') as f:
        json.dump(report, f, indent=2)

    over_n  = sum(1 for g in report['games'] if g['totalPick'] == 'over')
    under_n = sum(1 for g in report['games'] if g['totalPick'] == 'under')
    print(f'[TotalReport] {len(report["games"])} games: {over_n} over, {under_n} under → {OUT_PATH}')
    if report['accuracy']:
        a = report['accuracy']
        print(f'[TotalReport] Historical: MAE={a["mae"]}, '
              f'{a["correct"]}/{a["totalPicks"]} picks correct '
              f'({a["accuracy"] or 0:.1%})')


if __name__ == '__main__':
    main()
