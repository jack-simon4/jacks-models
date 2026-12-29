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
import sys
import time
import requests
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(__file__))
from game_common import (
    NCAAM_ESPN_TO_CSV,
    ncaam_doc_id,
    batch_get_docs,
    commit_with_retry,
    update_freshness,
)

SA_JSON       = os.environ.get('FIREBASE_SERVICE_ACCOUNT', '')
LOOKBACK_DAYS = 7


def resolve_name(espn_short: str) -> str:
    return NCAAM_ESPN_TO_CSV.get(espn_short, espn_short)


def fetch_completed_games() -> tuple:
    """Return (games, failed_dates, all_failed).

    failed_dates: list of %Y%m%d strings where the ESPN request threw an exception.
    all_failed:   True only when every request in the lookback window errored.
    """
    games        = []
    today        = date.today()
    seen         = set()
    fetch_errors = 0
    failed_dates = []
    for offset in range(1, LOOKBACK_DAYS + 1):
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
            fetch_errors += 1
            failed_dates.append(d)

    all_failed = (fetch_errors == LOOKBACK_DAYS)
    if failed_dates and not all_failed:
        print(f'::warning:: [NCAAM Results] Partial fetch failure — could not retrieve dates: {failed_dates}')
    print(f'[NCAAM Results] {len(games)} completed games found in last {LOOKBACK_DAYS} days.')
    return games, failed_dates, all_failed


def update_ncaam_results():
    if not SA_JSON:
        print('[NCAAM Results] FIREBASE_SERVICE_ACCOUNT not set — skipping.')
        return

    games, failed_dates, fetch_failed = fetch_completed_games()
    update_freshness('ncaam_results', len(games),
                     status='partial' if (failed_dates or fetch_failed) else 'ok')
    if not games:
        if fetch_failed:
            print('::error:: [NCAAM Results] All ESPN requests failed — exiting non-zero.')
            sys.exit(1)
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
    pairs    = [(ncaam_doc_id(g['homeTeam'], g['awayTeam'], g['gameDate']), g) for g in games]
    doc_refs = [db.collection('games').document(did) for did, _ in pairs]

    existing, _ = batch_get_docs(db, doc_refs, label='NCAAM Results')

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
            commit_with_retry(batch, 'NCAAM Results')
            batch     = db.batch()
            batch_ops = 0

    if batch_ops > 0:
        commit_with_retry(batch, 'NCAAM Results')

    try:
        firebase_admin.delete_app(app)
    except Exception:
        pass
    print(f'[NCAAM Results] Done. Updated {updated}, created {created} game(s).')


if __name__ == '__main__':
    update_ncaam_results()
