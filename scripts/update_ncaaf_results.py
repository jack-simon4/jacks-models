"""
Fetch actual NCAAF game scores from CFBD and update Firestore predictions.
Runs daily in job 1 (update-stats) so results appear independently of picks generation.

doc_id format matches generate_ncaaf_picks.py exactly: ncaaf_{gameId}
Uses batch reads (get_all) + WriteBatch to avoid 429 quota errors.
"""

import json
import os
import sys
import time
import requests
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
from game_common import ncaaf_doc_id, batch_get_docs, commit_with_retry

CFBD_API_KEY = os.environ.get('CFBD_API_KEY', '')
SA_JSON      = os.environ.get('FIREBASE_SERVICE_ACCOUNT', '')
CFBD_BASE    = 'https://api.collegefootballdata.com'


def _cfbd_get(path: str, params: dict) -> tuple:
    """Return (data, had_error). had_error=True means HTTP failure, not empty data."""
    headers = {'Authorization': f'Bearer {CFBD_API_KEY}'}
    try:
        resp = requests.get(f'{CFBD_BASE}{path}', params=params, headers=headers, timeout=15)
        if resp.status_code == 200:
            return (resp.json() if isinstance(resp.json(), list) else []), False
        print(f'[NCAAF Results] CFBD {path} HTTP {resp.status_code}')
        return [], True
    except Exception as exc:
        print(f'[NCAAF Results] CFBD {path} error: {exc}')
        return [], True


def current_week(now: datetime) -> int:
    start = datetime(now.year, 8, 24, tzinfo=timezone.utc)
    return max(1, (now - start).days // 7)


def fetch_completed_games() -> tuple:
    """Return (games, all_failed). all_failed=True when every CFBD request errored."""
    if not CFBD_API_KEY:
        print('[NCAAF Results] CFBD_API_KEY not set — skipping.')
        return [], False  # not a fetch failure; just a no-op environment

    now  = datetime.now(timezone.utc)
    year = now.year
    week = current_week(now)
    weeks_to_check = [w for w in range(max(1, week - 2), week + 2)]

    games           = []
    seen            = set()
    total_requests  = 0
    request_errors  = 0

    for w in weeks_to_check:
        for params in [
            {'year': year, 'week': w, 'seasonType': 'regular', 'classification': 'fbs'},
            {'year': year, 'week': w, 'seasonType': 'regular'},
            {'year': year, 'week': w},
        ]:
            total_requests += 1
            raw, had_error = _cfbd_get('/games', params)
            if had_error:
                request_errors += 1
                time.sleep(0.2)
                continue
            if raw:
                for g in raw:
                    gid = g.get('id')
                    if gid in seen:
                        continue
                    if g.get('homePoints') is None or g.get('awayPoints') is None:
                        continue
                    seen.add(gid)
                    games.append({
                        'gameId':    gid,
                        'homeScore': int(g['homePoints']),
                        'awayScore': int(g['awayPoints']),
                    })
                break  # got results for this week
            time.sleep(0.2)
        time.sleep(0.2)

    # Also check postseason (bowl games / conference championships)
    total_requests += 1
    post, had_error = _cfbd_get('/games', {'year': year, 'seasonType': 'postseason'})
    if had_error:
        request_errors += 1
    else:
        for g in post:
            gid = g.get('id')
            if gid in seen:
                continue
            if g.get('homePoints') is None or g.get('awayPoints') is None:
                continue
            seen.add(gid)
            games.append({
                'gameId':    gid,
                'homeScore': int(g['homePoints']),
                'awayScore': int(g['awayPoints']),
            })

    all_failed = (total_requests > 0 and request_errors == total_requests)
    print(f'[NCAAF Results] {len(games)} completed games found.')
    return games, all_failed


def update_ncaaf_results():
    if not SA_JSON:
        print('[NCAAF Results] FIREBASE_SERVICE_ACCOUNT not set — skipping.')
        return

    games, fetch_failed = fetch_completed_games()
    if not games:
        if fetch_failed:
            print('::error:: [NCAAF Results] All CFBD requests failed — exiting non-zero.')
            sys.exit(1)
        print('[NCAAF Results] No completed games — nothing to update.')
        return

    try:
        import firebase_admin
        from firebase_admin import credentials, firestore as fb_firestore
    except ImportError:
        print('[NCAAF Results] firebase-admin not installed — skipping.')
        return

    try:
        cred = credentials.Certificate(json.loads(SA_JSON))
        app  = firebase_admin.initialize_app(cred, name='ncaaf_results')
        db   = fb_firestore.client(app)
    except Exception as exc:
        print(f'[NCAAF Results] Firestore init error: {exc}')
        return

    # Batch-read all candidate docs at once (retry on 429 — quota may be saturated
    # by earlier results scripts running in the same job)
    pairs    = [(ncaaf_doc_id(g['gameId']), g) for g in games]
    doc_refs = [db.collection('games').document(did) for did, _ in pairs]

    existing, _ = batch_get_docs(db, doc_refs, label='NCAAF Results')

    batch     = db.batch()
    batch_ops = 0
    updated   = 0

    for doc_id, g in pairs:
        snap = existing.get(doc_id)
        if not (snap and snap.exists):
            continue   # only update docs created by the picks script (don't create bare results)
        if snap.to_dict().get('actualHomeScore') is not None:
            continue   # already has scores

        doc_ref = db.collection('games').document(doc_id)
        batch.update(doc_ref, {
            'actualHomeScore': g['homeScore'],
            'actualAwayScore': g['awayScore'],
        })
        batch_ops += 1
        updated   += 1

        if batch_ops >= 500:
            commit_with_retry(batch, 'NCAAF Results')
            batch     = db.batch()
            batch_ops = 0

    if batch_ops > 0:
        commit_with_retry(batch, 'NCAAF Results')

    try:
        firebase_admin.delete_app(app)
    except Exception:
        pass
    print(f'[NCAAF Results] Done. Updated {updated} game(s).')


if __name__ == '__main__':
    update_ncaaf_results()
