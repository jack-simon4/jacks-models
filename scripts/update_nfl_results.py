"""
Fetch actual NFL game scores and update Firestore predictions.
Tries nfl_data_py PBP first; falls back to ESPN scoreboard API.

Uses WriteBatch for all Firestore writes to avoid 429 quota errors.
"""

import json
import os
import time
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


def fetch_espn_full_games() -> list:
    """Return completed NFL games with full metadata from ESPN for the last 3 weeks.
    Queries by week number (not calendar date) because NFL plays Thu/Sun/Mon only.
    """
    import requests
    games      = []
    seen_events = set()
    base_url   = 'https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard'

    # Discover current week/year from ESPN's default scoreboard response
    current_week = 14
    season_year  = date.today().year if date.today().month > 7 else date.today().year - 1
    try:
        resp = requests.get(base_url, timeout=15, headers={'User-Agent': 'Mozilla/5.0'})
        if resp.status_code == 200:
            meta = resp.json()
            current_week = meta.get('week', {}).get('number', current_week)
            season_year  = meta.get('season', {}).get('year', season_year)
    except Exception as exc:
        print(f'[NFL Results] ESPN meta fetch failed: {exc}')

    weeks_to_check = range(max(1, current_week - 2), current_week + 1)
    print(f'[NFL Results] Checking weeks {list(weeks_to_check)} of {season_year}...')

    for week_num in weeks_to_check:
        url = f'{base_url}?week={week_num}&seasontype=2&year={season_year}'
        try:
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
                if h_score <= 0 and a_score <= 0:
                    continue
                vegas_spread = None
                try:
                    odds = comp.get('odds', [])
                    if odds and odds[0].get('spread') is not None:
                        vegas_spread = round(-float(odds[0]['spread']), 1)  # negate: positive = home favored
                except (ValueError, TypeError):
                    pass
                game_time = event.get('date', '')
                games.append({
                    'homeTeam':    home_name,
                    'awayTeam':    away_name,
                    'homeScore':   h_score,
                    'awayScore':   a_score,
                    'gameDate':    game_time[:10],
                    'gameTime':    game_time,
                    'vegasSpread': vegas_spread,
                })
        except Exception as exc:
            print(f'[NFL Results] ESPN fetch for week {week_num} failed: {exc}')

    print(f'[NFL Results] ESPN: {len(games)} completed games found.')
    return games


def _doc_id(home: str, away: str, game_date: str) -> str:
    h = home.replace(' ', '_').replace("'", '')
    a = away.replace(' ', '_').replace("'", '')
    return f'nfl_{h}_{a}_{game_date}'


def _commit_with_retry(batch, label='batch'):
    for attempt in range(1, 4):
        try:
            batch.commit()
            return
        except Exception as exc:
            if '429' in str(exc) and attempt < 3:
                wait = 10 * attempt
                print(f'[{label}] 429 on commit — retrying in {wait}s...')
                time.sleep(wait)
            else:
                raise


def update_nfl_results():
    if not SA_JSON:
        print('[NFL Results] FIREBASE_SERVICE_ACCOUNT not set; skipping.')
        return

    today  = date.today()
    season = today.year if today.month >= 8 else today.year - 1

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
    except Exception as exc:
        print(f'[NFL Results] Firestore init error: {exc}')
        return

    updated = created = 0

    pbp_results = fetch_results_pbp(season)
    if pbp_results:
        from google.cloud.firestore_v1.base_query import FieldFilter
        pending = list(
            db.collection('games')
                .where(filter=FieldFilter('sport', '==', 'NFL'))
                .where(filter=FieldFilter('actualHomeScore', '==', None))
                .stream()
        )
        print(f'[NFL Results] {len(pending)} pending NFL games in Firestore.')

        batch     = db.batch()
        batch_ops = 0
        for doc in pending:
            data = doc.to_dict()
            key  = (data.get('homeTeam', ''), data.get('awayTeam', ''))
            if key in pbp_results:
                h, a = pbp_results[key]
                batch.update(doc.reference, {'actualHomeScore': h, 'actualAwayScore': a})
                print(f'  [Updated] {key[1]} @ {key[0]}: {a}-{h}')
                batch_ops += 1
                updated   += 1
                if batch_ops >= 500:
                    _commit_with_retry(batch, 'NFL Results')
                    batch     = db.batch()
                    batch_ops = 0

        if batch_ops > 0:
            _commit_with_retry(batch, 'NFL Results')
    else:
        # ESPN fallback: batch read + batch write
        print('[NFL Results] PBP returned no data — trying ESPN fallback.')
        espn_games = fetch_espn_full_games()
        if not espn_games:
            print('[NFL Results] No completed games found.')
            firebase_admin.delete_app(app)
            return

        pairs    = [(_doc_id(g['homeTeam'], g['awayTeam'], g['gameDate']), g) for g in espn_games]
        doc_refs = [db.collection('games').document(did) for did, _ in pairs]

        existing   = {}
        failed_ids = set()  # doc IDs whose batch-read chunk failed — skip to prevent overwrite
        chunk_size = 25
        for i in range(0, len(doc_refs), chunk_size):
            chunk   = doc_refs[i:i + chunk_size]
            success = False
            for attempt in range(1, 4):
                try:
                    for snap in db.get_all(chunk):
                        existing[snap.id] = snap
                    success = True
                    break
                except Exception as exc:
                    if '429' in str(exc) and attempt < 3:
                        wait = 30 * attempt
                        print(f'[NFL Results] 429 on batch read — retrying in {wait}s...')
                        time.sleep(wait)
                    else:
                        print(f'[NFL Results] Batch read error: {exc}')
                        break
            if not success:
                for ref in chunk:
                    failed_ids.add(ref.id)
            time.sleep(0.5)

        batch     = db.batch()
        batch_ops = 0
        for doc_id, g in pairs:
            if doc_id in failed_ids:
                continue  # batch read failed — skip to avoid overwriting existing data
            doc_ref = db.collection('games').document(doc_id)
            snap    = existing.get(doc_id)
            if snap and snap.exists:
                if snap.to_dict().get('actualHomeScore') is None:
                    batch.update(doc_ref, {
                        'actualHomeScore': g['homeScore'],
                        'actualAwayScore': g['awayScore'],
                    })
                    print(f'  [Updated] {g["awayTeam"]} @ {g["homeTeam"]}: {g["awayScore"]}-{g["homeScore"]}')
                    batch_ops += 1
                    updated   += 1
            else:
                doc_data = {
                    'sport':           'NFL',
                    'homeTeam':        g['homeTeam'],
                    'awayTeam':        g['awayTeam'],
                    'actualHomeScore': g['homeScore'],
                    'actualAwayScore': g['awayScore'],
                    'gameDate':        g['gameDate'],
                    'gameTime':        g['gameTime'],
                    'timestamp':       fb_firestore.SERVER_TIMESTAMP,
                }
                if g.get('vegasSpread') is not None:
                    doc_data['vegasSpread'] = g['vegasSpread']
                batch.set(doc_ref, doc_data, merge=True)
                print(f'  [Created] {g["awayTeam"]} @ {g["homeTeam"]}: {g["awayScore"]}-{g["homeScore"]}')
                batch_ops += 1
                created   += 1

            if batch_ops >= 500:
                _commit_with_retry(batch, 'NFL Results')
                batch     = db.batch()
                batch_ops = 0

        if batch_ops > 0:
            _commit_with_retry(batch, 'NFL Results')

    try:
        firebase_admin.delete_app(app)
    except Exception:
        pass
    print(f'[NFL Results] Done. Updated {updated}, created {created} game(s).')


if __name__ == '__main__':
    update_nfl_results()
