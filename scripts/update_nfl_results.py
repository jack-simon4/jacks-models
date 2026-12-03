"""
Fetch actual NFL game scores and update Firestore predictions.
Tries nfl_data_py PBP first; falls back to ESPN scoreboard API.
"""

import json
import os
from datetime import date, timedelta

try:
    import nfl_data_py as nfl
    import pandas as pd
    HAS_NFL_DATA_PY = True
except ImportError:
    HAS_NFL_DATA_PY = False

SA_JSON = os.environ.get('FIREBASE_SERVICE_ACCOUNT', '')

TEAM_NAMES = {
    'ARI': 'Arizona Cardinals',    'ATL': 'Atlanta Falcons',
    'BAL': 'Baltimore Ravens',     'BUF': 'Buffalo Bills',
    'CAR': 'Carolina Panthers',    'CHI': 'Chicago Bears',
    'CIN': 'Cincinnati Bengals',   'CLE': 'Cleveland Browns',
    'DAL': 'Dallas Cowboys',       'DEN': 'Denver Broncos',
    'DET': 'Detroit Lions',        'GB':  'Green Bay Packers',
    'HOU': 'Houston Texans',       'IND': 'Indianapolis Colts',
    'JAX': 'Jacksonville Jaguars', 'KC':  'Kansas City Chiefs',
    'LV':  'Las Vegas Raiders',    'LAC': 'Los Angeles Chargers',
    'LA':  'Los Angeles Rams',     'MIA': 'Miami Dolphins',
    'MIN': 'Minnesota Vikings',    'NE':  'New England Patriots',
    'NO':  'New Orleans Saints',   'NYG': 'New York Giants',
    'NYJ': 'New York Jets',        'PHI': 'Philadelphia Eagles',
    'PIT': 'Pittsburgh Steelers',  'SF':  'San Francisco 49ers',
    'SEA': 'Seattle Seahawks',     'TB':  'Tampa Bay Buccaneers',
    'TEN': 'Tennessee Titans',     'WAS': 'Washington Commanders',
}

ESPN_REMAP = {'WSH': 'WAS', 'JAC': 'JAX'}


def fetch_results_pbp(season: int) -> dict:
    """Return {(home_name, away_name): (home_score, away_score)} via nfl_data_py PBP."""
    if not HAS_NFL_DATA_PY:
        return {}
    cols = ['game_id', 'season_type', 'home_team', 'away_team', 'home_score', 'away_score']
    print(f'[NFL Results] Fetching {season} PBP for final scores...')
    try:
        pbp = nfl.import_pbp_data([season], columns=cols)
    except Exception as exc:
        print(f'[NFL Results] PBP fetch failed: {exc}')
        return {}

    pbp = pbp[pbp['season_type'] == 'REG'].copy()
    if pbp.empty:
        return {}

    for c in ['home_score', 'away_score']:
        pbp[c] = pd.to_numeric(pbp[c], errors='coerce')

    finals = pbp.groupby('game_id').agg(
        home_team  = ('home_team',  'first'),
        away_team  = ('away_team',  'first'),
        home_score = ('home_score', 'max'),
        away_score = ('away_score', 'max'),
    ).reset_index()

    finals = finals[finals['home_score'] > 0]
    if finals.empty:
        return {}

    results = {}
    for _, row in finals.iterrows():
        home_name = TEAM_NAMES.get(row['home_team'], row['home_team'])
        away_name = TEAM_NAMES.get(row['away_team'], row['away_team'])
        results[(home_name, away_name)] = (int(row['home_score']), int(row['away_score']))

    print(f'[NFL Results] {len(results)} completed games found in PBP.')
    return results


def fetch_results_espn() -> dict:
    """Return {(home_name, away_name): (home_score, away_score)} via ESPN scoreboard for last 10 days."""
    import requests
    results = {}
    today = date.today()
    # Fetch two separate weeks: current week and 7 days back to catch MNF/previous week
    dates_to_try = [
        today.strftime('%Y%m%d'),
        (today - timedelta(days=7)).strftime('%Y%m%d'),
    ]
    seen_events = set()
    for d in dates_to_try:
        try:
            url = f'https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?dates={d}'
            resp = requests.get(url, timeout=15, headers={'User-Agent': 'Mozilla/5.0'})
            resp.raise_for_status()
            for event in resp.json().get('events', []):
                eid = event.get('id')
                if eid in seen_events:
                    continue
                seen_events.add(eid)
                comp = event.get('competitions', [{}])[0]
                if not comp.get('status', {}).get('type', {}).get('completed', False):
                    continue
                competitors = comp.get('competitors', [])
                home_c = next((c for c in competitors if c.get('homeAway') == 'home'), None)
                away_c = next((c for c in competitors if c.get('homeAway') == 'away'), None)
                if not home_c or not away_c:
                    continue
                h_abbr = ESPN_REMAP.get(home_c['team']['abbreviation'], home_c['team']['abbreviation'])
                a_abbr = ESPN_REMAP.get(away_c['team']['abbreviation'], away_c['team']['abbreviation'])
                home_name = TEAM_NAMES.get(h_abbr, h_abbr)
                away_name = TEAM_NAMES.get(a_abbr, a_abbr)
                try:
                    h_score = int(home_c.get('score', 0))
                    a_score = int(away_c.get('score', 0))
                except (ValueError, TypeError):
                    continue
                if h_score > 0 or a_score > 0:
                    results[(home_name, away_name)] = (h_score, a_score)
        except Exception as exc:
            print(f'[NFL Results] ESPN fetch for {d} failed: {exc}')

    print(f'[NFL Results] ESPN fallback: {len(results)} completed games found.')
    return results


def fetch_results(season: int) -> dict:
    """Get completed NFL game scores, trying nfl_data_py then ESPN."""
    results = fetch_results_pbp(season)
    if not results:
        print('[NFL Results] PBP returned no data — trying ESPN fallback.')
        results = fetch_results_espn()
    return results


def update_nfl_results():
    if not SA_JSON:
        print('[NFL Results] FIREBASE_SERVICE_ACCOUNT not set; skipping.')
        return

    today  = date.today()
    season = today.year if today.month >= 8 else today.year - 1

    results = fetch_results(season)
    if not results:
        return

    try:
        import firebase_admin
        from firebase_admin import credentials, firestore as fb_firestore
    except ImportError:
        print('[NFL Results] firebase-admin not installed; skipping.')
        return

    try:
        cred = credentials.Certificate(json.loads(SA_JSON))
        app  = firebase_admin.initialize_app(cred, name='nfl_results')
        db   = fb_firestore.client(app)

        from google.cloud.firestore_v1.base_query import FieldFilter
        pending = list(
            db.collection('games')
                .where(filter=FieldFilter('sport', '==', 'NFL'))
                .where(filter=FieldFilter('actualHomeScore', '==', None))
                .stream()
        )
        print(f'[NFL Results] {len(pending)} pending NFL games in Firestore.')

        updated = 0
        for doc in pending:
            data = doc.to_dict()
            key  = (data.get('homeTeam', ''), data.get('awayTeam', ''))
            if key in results:
                h_score, a_score = results[key]
                doc.reference.update({
                    'actualHomeScore': h_score,
                    'actualAwayScore': a_score,
                })
                print(f'  [Updated] {key[1]} @ {key[0]}: {a_score}-{h_score}')
                updated += 1

        firebase_admin.delete_app(app)
        print(f'[NFL Results] Done. Updated {updated} game(s).')
    except Exception as exc:
        print(f'[NFL Results] Firestore error: {exc}')


if __name__ == '__main__':
    update_nfl_results()
