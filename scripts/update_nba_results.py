"""
Fetch actual NBA game scores from ESPN and update Firestore predictions.
Runs daily in job 1 (update-stats) so results appear independently of picks generation.

Uses batch reads (get_all) + WriteBatch so the entire update is 2 API calls
regardless of how many games there are, avoiding 429 quota errors.
"""

import json
import os
import time
import requests
from datetime import date, timedelta

SA_JSON = os.environ.get('FIREBASE_SERVICE_ACCOUNT', '')

ABBREV_TO_NAME = {
    'ATL': 'Atlanta Hawks',          'BOS': 'Boston Celtics',
    'BKN': 'Brooklyn Nets',          'CHA': 'Charlotte Hornets',
    'CHI': 'Chicago Bulls',          'CLE': 'Cleveland Cavaliers',
    'DAL': 'Dallas Mavericks',       'DEN': 'Denver Nuggets',
    'DET': 'Detroit Pistons',        'GS':  'Golden State Warriors',
    'GSW': 'Golden State Warriors',  'HOU': 'Houston Rockets',
    'IND': 'Indiana Pacers',         'LAC': 'Los Angeles Clippers',
    'LAL': 'Los Angeles Lakers',     'MEM': 'Memphis Grizzlies',
    'MIA': 'Miami Heat',             'MIL': 'Milwaukee Bucks',
    'MIN': 'Minnesota Timberwolves', 'NO':  'New Orleans Pelicans',
    'NOP': 'New Orleans Pelicans',   'NY':  'New York Knicks',
    'NYK': 'New York Knicks',        'OKC': 'Oklahoma City Thunder',
    'ORL': 'Orlando Magic',          'PHI': 'Philadelphia 76ers',
    'PHX': 'Phoenix Suns',           'POR': 'Portland Trail Blazers',
    'SAC': 'Sacramento Kings',       'SA':  'San Antonio Spurs',
    'SAS': 'San Antonio Spurs',      'TOR': 'Toronto Raptors',
    'UTA': 'Utah Jazz',              'UTAH':'Utah Jazz',
    'WAS': 'Washington Wizards',     'WSH': 'Washington Wizards',
}


def _doc_id(home: str, away: str, game_date: str) -> str:
    h = home.replace(' ', '_').replace("'", '')
    a = away.replace(' ', '_').replace("'", '')
    return f'nba_{h}_{a}_{game_date}'


def fetch_completed_games() -> list:
    games = []
    today = date.today()
    seen  = set()
    for offset in range(1, 4):
        d = (today - timedelta(days=offset)).strftime('%Y%m%d')
        try:
            url  = f'https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={d}'
            resp = requests.get(url, timeout=15, headers={'User-Agent': 'Mozilla/5.0'})
            resp.raise_for_status()
            for event in resp.json().get('events', []):
                eid = event.get('id')
                if eid in seen:
                    continue
                seen.add(eid)
                comp = (event.get('competitions') or [{}])[0]
                if not comp.get('status', {}).get('type', {}).get('completed', False):
                    continue
                competitors = comp.get('competitors', [])
                home_c = next((c for c in competitors if c.get('homeAway') == 'home'), None)
                away_c = next((c for c in competitors if c.get('homeAway') == 'away'), None)
                if not home_c or not away_c:
                    continue
                h_abbr    = (home_c.get('team') or {}).get('abbreviation', '')
                a_abbr    = (away_c.get('team') or {}).get('abbreviation', '')
                home_name = ABBREV_TO_NAME.get(h_abbr)
                away_name = ABBREV_TO_NAME.get(a_abbr)
                if not home_name or not away_name:
                    print(f'[NBA Results] Unknown abbrev: {h_abbr}/{a_abbr} — skipping.')
                    continue
                try:
                    h_score = int(home_c.get('score', 0))
                    a_score = int(away_c.get('score', 0))
                except (ValueError, TypeError):
                    continue
                if h_score <= 0 and a_score <= 0:
                    continue
                vegas_spread = None
                try:
                    odds = comp.get('odds') or []
                    if odds and odds[0].get('spread') is not None:
                        vegas_spread = round(-float(odds[0]['spread']), 1)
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
            print(f'[NBA Results] ESPN fetch for {d} failed: {exc}')

    print(f'[NBA Results] {len(games)} completed games found in last 3 days.')
    return games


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


def update_nba_results():
    if not SA_JSON:
        print('[NBA Results] FIREBASE_SERVICE_ACCOUNT not set — skipping.')
        return

    games = fetch_completed_games()
    if not games:
        print('[NBA Results] No completed games — nothing to update.')
        return

    try:
        import firebase_admin
        from firebase_admin import credentials, firestore as fb_firestore
    except ImportError:
        print('[NBA Results] firebase-admin not installed — skipping.')
        return

    try:
        cred = credentials.Certificate(json.loads(SA_JSON))
        app  = firebase_admin.initialize_app(cred, name='nba_results')
        db   = fb_firestore.client(app)
    except Exception as exc:
        print(f'[NBA Results] Firestore init error: {exc}')
        return

    # Build (doc_id, game) pairs and batch-read all docs at once
    pairs    = [(_doc_id(g['homeTeam'], g['awayTeam'], g['gameDate']), g) for g in games]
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
                    print(f'[NBA Results] 429 on batch read — retrying in {wait}s...')
                    time.sleep(wait)
                else:
                    print(f'[NBA Results] Batch read error: {exc}')
                    break
        if not success:
            for ref in chunk:
                failed_ids.add(ref.id)
        time.sleep(0.3)

    # Queue all writes in a single WriteBatch
    batch      = db.batch()
    batch_ops  = 0
    updated    = created = 0

    for doc_id, g in pairs:
        if doc_id in failed_ids:
            continue  # batch read failed — skip to avoid overwriting existing spread data
        doc_ref = db.collection('games').document(doc_id)
        snap    = existing.get(doc_id)

        if snap and snap.exists:
            existing_data = snap.to_dict()
            if existing_data.get('actualHomeScore') is None:
                update = {
                    'actualHomeScore': g['homeScore'],
                    'actualAwayScore': g['awayScore'],
                }
                # Backfill spread if the picks script missed it and ESPN still has it
                if existing_data.get('vegasSpread') is None and g.get('vegasSpread') is not None:
                    update['vegasSpread'] = g['vegasSpread']
                batch.update(doc_ref, update)
                batch_ops += 1
                updated   += 1
                print(f'  [Updated] {g["awayTeam"]} @ {g["homeTeam"]}: {g["awayScore"]}-{g["homeScore"]}')
            elif existing_data.get('vegasSpread') is None and g.get('vegasSpread') is not None:
                # Scores already present but spread was never saved — backfill just the spread
                batch.update(doc_ref, {'vegasSpread': g['vegasSpread']})
                batch_ops += 1
                updated   += 1
                print(f'  [Spread backfill] {g["awayTeam"]} @ {g["homeTeam"]}: spread={g["vegasSpread"]}')
        else:
            doc_data = {
                'sport':           'NBA',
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
            batch_ops += 1
            created   += 1
            print(f'  [Created] {g["awayTeam"]} @ {g["homeTeam"]}: {g["awayScore"]}-{g["homeScore"]}')

        if batch_ops >= 500:
            _commit_with_retry(batch, 'NBA Results')
            batch     = db.batch()
            batch_ops = 0

    if batch_ops > 0:
        _commit_with_retry(batch, 'NBA Results')

    try:
        firebase_admin.delete_app(app)
    except Exception:
        pass
    print(f'[NBA Results] Done. Updated {updated}, created {created} game(s).')


if __name__ == '__main__':
    update_nba_results()
