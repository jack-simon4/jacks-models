"""
Fetch actual NCAA Men's Basketball game scores from ESPN and update Firestore.
Runs daily in job 1 (update-stats) so results appear independently of picks generation.

Uses batch reads (get_all) + WriteBatch so the entire update is 2 API calls
regardless of how many games there are, avoiding 429 quota errors.

doc_id format matches generate_ncaam_picks.py exactly:
  ncaam_{h_norm}_{a_norm}_{UTC_date}
  where norm = name.replace(' ', '_').replace("'", '').replace('.', '')
"""

import json
import os
import time
import requests
from datetime import date, timedelta

SA_JSON = os.environ.get('FIREBASE_SERVICE_ACCOUNT', '')

# Must match generate_ncaam_picks.py ESPN_TO_CSV exactly
ESPN_TO_CSV = {
    'Abilene Chrstn':   'Abilene Christian',
    'Alcorn St':        'Alcorn St.',
    'App State':        'Appalachian St.',
    'Arizona St':       'Arizona St.',
    'Arkansas St':      'Arkansas St.',
    'Ball State':       'Ball St.',
    'Bethune':          'Bethune Cookman',
    'Boston U':         'Boston University',
    'BYU':              'Brigham Young',
    'C Arkansas':       'Central Arkansas',
    'C Connecticut':    'Central Connecticut',
    'C Michigan':       'Central Michigan',
    'Charleston So':    'Charleston Southern',
    'Chicago St':       'Chicago St.',
    'Coastal':          'Coastal Carolina',
    'Colorado St':      'Colorado St.',
    'Delaware St':      'Delaware St.',
    'E Illinois':       'Eastern Illinois',
    'E Kentucky':       'Eastern Kentucky',
    'E Michigan':       'Eastern Michigan',
    'E Washington':     'Eastern Washington',
    'ETSU':             'East Tennessee St.',
    'FAU':              'Florida Atlantic',
    'FDU':              'Fairleigh Dickinson',
    'FGCU':             'Florida Gulf Coast',
    'Florida St':       'Florida St.',
    'Fresno St':        'Fresno St.',
    'G Washington':     'George Washington',
    'GA Southern':      'Georgia Southern',
    'Gardner-Webb':     'Gardner Webb',
    'Georgia St':       'Georgia St.',
    'Grambling':        'Grambling St.',
    "Hawai'i":          'Hawaii',
    'Idaho St':         'Idaho St.',
    'Illinois St':      'Illinois St.',
    'Indiana St':       'Indiana St.',
    'Iowa State':       'Iowa St.',
    'Jackson St':       'Jackson St.',
    'Jax State':        'Jacksonville St.',
    'Kennesaw St':      'Kennesaw St.',
    'Kent State':       'Kent St.',
    'Long Beach St':    'Long Beach St.',
    'Long Island':      'Long Island University',
    'MD Eastern':       'Maryland-Eastern Shore',
    'Miami':            'Miami FL',
    'Michigan St':      'Michigan St.',
    'Mississippi St':   'Mississippi St.',
    'Montana St':       'Montana St.',
    'Morehead St':      'Morehead St.',
    'Morgan St':        'Morgan St.',
    'Mount St Marys':   "Mount St. Mary's",
    'MTSU':             'Middle Tennessee',
    'Murray St':        'Murray St.',
    'N Colorado':       'Northern Colorado',
    'N Illinois':       'Northern Illinois',
    'N Kentucky':       'Northern Kentucky',
    'Norfolk St':       'Norfolk St.',
    'Ohio State':       'Ohio St.',
    'Oklahoma St':      'Oklahoma St.',
    'Omaha':            'Nebraska Omaha',
    'Oregon St':        'Oregon St.',
    'Penn State':       'Penn St.',
    'Pitt':             'Pittsburgh',
    'Prairie View':     'Prairie View A&M',
    'Sacramento St':    'Sacramento St.',
    'San Jose St':      'San Jose St.',
    'Santa Barbara':    'UC Santa Barbara',
    'SC Upstate':       'USC Upstate',
    'Seattle U':        'Seattle',
    'Tarleton St':      'Tarleton St.',
    'Tennessee St':     'Tennessee St.',
    'Texas A&M-CC':     'Texas A&M Corpus Chris',
    'Texas St':         'Texas St.',
    'UAB':              'Alabama-Birmingham',
    'USC':              'Southern California',
    'UT Rio Grande':    'UT Rio Grande Valley',
    'UTEP':             'Texas-El Paso',
    'UTSA':             'UT San Antonio',
    'Utah State':       'Utah St.',
    'Washington St':    'Washington St.',
    'Weber St':         'Weber St.',
    'Western KY':       'Western Kentucky',
    'Wright St':        'Wright St.',
    'Youngstown St':    'Youngstown St.',
}


def resolve_name(espn_short: str) -> str:
    return ESPN_TO_CSV.get(espn_short, espn_short)


def _doc_id(home: str, away: str, date_str: str) -> str:
    h = home.replace(' ', '_').replace("'", '').replace('.', '')
    a = away.replace(' ', '_').replace("'", '').replace('.', '')
    return f'ncaam_{h}_{a}_{date_str}'


def fetch_completed_games() -> list:
    games = []
    today = date.today()
    seen  = set()
    for offset in range(1, 4):
        d   = (today - timedelta(days=offset)).strftime('%Y%m%d')
        url = (f'https://site.api.espn.com/apis/site/v2/sports/basketball'
               f'/mens-college-basketball/scoreboard?dates={d}&groups=50&limit=300')
        try:
            resp = requests.get(url, timeout=20, headers={'User-Agent': 'Mozilla/5.0'})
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
                home_name = resolve_name((home_c.get('team') or {}).get('shortDisplayName', ''))
                away_name = resolve_name((away_c.get('team') or {}).get('shortDisplayName', ''))
                try:
                    h_score = int(home_c.get('score', 0))
                    a_score = int(away_c.get('score', 0))
                except (ValueError, TypeError):
                    continue
                if h_score <= 0 and a_score <= 0:
                    continue
                game_time = event.get('date', '')
                games.append({
                    'homeTeam':  home_name,
                    'awayTeam':  away_name,
                    'homeScore': h_score,
                    'awayScore': a_score,
                    'gameTime':  game_time,
                    'gameDate':  game_time[:10],
                })
            time.sleep(0.3)
        except Exception as exc:
            print(f'[NCAAM Results] ESPN fetch for {d} failed: {exc}')

    print(f'[NCAAM Results] {len(games)} completed games found in last 3 days.')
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


def update_ncaam_results():
    if not SA_JSON:
        print('[NCAAM Results] FIREBASE_SERVICE_ACCOUNT not set — skipping.')
        return

    games = fetch_completed_games()
    if not games:
        print('[NCAAM Results] No completed games — nothing to update.')
        return

    try:
        import firebase_admin
        from firebase_admin import credentials, firestore as fb_firestore
    except ImportError:
        print('[NCAAM Results] firebase-admin not installed — skipping.')
        return

    try:
        cred = credentials.Certificate(json.loads(SA_JSON))
        app  = firebase_admin.initialize_app(cred, name='ncaam_results')
        db   = fb_firestore.client(app)
    except Exception as exc:
        print(f'[NCAAM Results] Firestore init error: {exc}')
        return

    # Build (doc_id, game) pairs and batch-read all docs at once
    pairs    = [(_doc_id(g['homeTeam'], g['awayTeam'], g['gameDate']), g) for g in games]
    doc_refs = [db.collection('games').document(did) for did, _ in pairs]

    existing = {}
    chunk_size = 25
    for i in range(0, len(doc_refs), chunk_size):
        chunk = doc_refs[i:i + chunk_size]
        for attempt in range(1, 4):
            try:
                for snap in db.get_all(chunk):
                    existing[snap.id] = snap
                break
            except Exception as exc:
                if '429' in str(exc) and attempt < 3:
                    wait = 30 * attempt
                    print(f'[NCAAM Results] 429 on batch read — retrying in {wait}s...')
                    time.sleep(wait)
                else:
                    print(f'[NCAAM Results] Batch read error: {exc}')
                    break
        time.sleep(0.3)

    # Queue all writes in a single WriteBatch (max 500 ops per commit)
    batch     = db.batch()
    batch_ops = 0
    updated   = created = 0

    for doc_id, g in pairs:
        doc_ref = db.collection('games').document(doc_id)
        snap    = existing.get(doc_id)

        if snap and snap.exists:
            if snap.to_dict().get('actualHomeScore') is None:
                batch.update(doc_ref, {
                    'actualHomeScore': g['homeScore'],
                    'actualAwayScore': g['awayScore'],
                })
                batch_ops += 1
                updated   += 1
        else:
            batch.set(doc_ref, {
                'sport':           'NCAAM',
                'homeTeam':        g['homeTeam'],
                'awayTeam':        g['awayTeam'],
                'actualHomeScore': g['homeScore'],
                'actualAwayScore': g['awayScore'],
                'gameDate':        g['gameDate'],
                'gameTime':        g['gameTime'],
                'timestamp':       fb_firestore.SERVER_TIMESTAMP,
            }, merge=True)
            batch_ops += 1
            created   += 1

        if batch_ops >= 500:
            _commit_with_retry(batch, 'NCAAM Results')
            batch     = db.batch()
            batch_ops = 0

    if batch_ops > 0:
        _commit_with_retry(batch, 'NCAAM Results')

    try:
        firebase_admin.delete_app(app)
    except Exception:
        pass
    print(f'[NCAAM Results] Done. Updated {updated}, created {created} game(s).')


if __name__ == '__main__':
    update_ncaam_results()
