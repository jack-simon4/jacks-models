"""
Fetch actual NBA game scores from ESPN and update Firestore predictions.
Runs daily in job 1 (update-stats) so results appear independently of picks generation.

Checks the last 3 days' completed games, then:
  - Updates existing docs that have no actual score yet.
  - Creates minimal docs for completed games never predicted (quota-gap coverage).
"""

import json
import os
import requests
from datetime import date, timedelta, timezone, datetime

SA_JSON = os.environ.get('FIREBASE_SERVICE_ACCOUNT', '')

ABBREV_TO_NAME = {
    'ATL': 'Atlanta Hawks',       'BOS': 'Boston Celtics',
    'BKN': 'Brooklyn Nets',       'CHA': 'Charlotte Hornets',
    'CHI': 'Chicago Bulls',       'CLE': 'Cleveland Cavaliers',
    'DAL': 'Dallas Mavericks',    'DEN': 'Denver Nuggets',
    'DET': 'Detroit Pistons',     'GS':  'Golden State Warriors',
    'GSW': 'Golden State Warriors','HOU': 'Houston Rockets',
    'IND': 'Indiana Pacers',      'LAC': 'Los Angeles Clippers',
    'LAL': 'Los Angeles Lakers',  'MEM': 'Memphis Grizzlies',
    'MIA': 'Miami Heat',          'MIL': 'Milwaukee Bucks',
    'MIN': 'Minnesota Timberwolves','NO': 'New Orleans Pelicans',
    'NOP': 'New Orleans Pelicans','NY':  'New York Knicks',
    'NYK': 'New York Knicks',     'OKC': 'Oklahoma City Thunder',
    'ORL': 'Orlando Magic',       'PHI': 'Philadelphia 76ers',
    'PHX': 'Phoenix Suns',        'POR': 'Portland Trail Blazers',
    'SAC': 'Sacramento Kings',    'SA':  'San Antonio Spurs',
    'SAS': 'San Antonio Spurs',   'TOR': 'Toronto Raptors',
    'UTA': 'Utah Jazz',           'UTAH':'Utah Jazz',
    'WAS': 'Washington Wizards',  'WSH': 'Washington Wizards',
}


def fetch_completed_games() -> list:
    """Return completed NBA games from ESPN for the last 3 days."""
    games = []
    today = date.today()
    seen = set()
    for offset in range(1, 4):   # yesterday, 2 days ago, 3 days ago
        d = (today - timedelta(days=offset)).strftime('%Y%m%d')
        try:
            url = f'https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={d}'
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
                h_abbr = (home_c.get('team') or {}).get('abbreviation', '')
                a_abbr = (away_c.get('team') or {}).get('abbreviation', '')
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
                    'gameDate':    game_time[:10],   # UTC date
                    'gameTime':    game_time,
                    'vegasSpread': vegas_spread,
                })
        except Exception as exc:
            print(f'[NBA Results] ESPN fetch for {d} failed: {exc}')

    print(f'[NBA Results] {len(games)} completed games found in last 3 days.')
    return games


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

    updated = created = 0
    for g in games:
        home    = g['homeTeam']
        away    = g['awayTeam']
        h_norm  = home.replace(' ', '_').replace("'", '')
        a_norm  = away.replace(' ', '_').replace("'", '')
        doc_id  = f'nba_{h_norm}_{a_norm}_{g["gameDate"]}'
        doc_ref = db.collection('games').document(doc_id)
        try:
            existing = doc_ref.get()
            if existing.exists:
                if existing.to_dict().get('actualHomeScore') is None:
                    doc_ref.update({
                        'actualHomeScore': g['homeScore'],
                        'actualAwayScore': g['awayScore'],
                    })
                    print(f'  [Updated] {away} @ {home}: {g["awayScore"]}-{g["homeScore"]}')
                    updated += 1
            else:
                doc_ref.set({
                    'sport':           'NBA',
                    'homeTeam':        home,
                    'awayTeam':        away,
                    'actualHomeScore': g['homeScore'],
                    'actualAwayScore': g['awayScore'],
                    'gameDate':        g['gameDate'],
                    'gameTime':        g['gameTime'],
                    'vegasSpread':     g.get('vegasSpread'),
                    'timestamp':       fb_firestore.SERVER_TIMESTAMP,
                })
                print(f'  [Created] {away} @ {home}: {g["awayScore"]}-{g["homeScore"]}')
                created += 1
        except Exception as exc:
            print(f'  [Error] {away} @ {home}: {exc}')

    try:
        firebase_admin.delete_app(app)
    except Exception:
        pass
    print(f'[NBA Results] Done. Updated {updated}, created {created} game(s).')


if __name__ == '__main__':
    update_nba_results()
