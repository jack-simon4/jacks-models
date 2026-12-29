"""
Fetch actual MLB game results and update Firestore predictions.

Queries the 'games' collection where actualHomeScore is null (server-side),
then filters to sport==MLB in Python.  Using the null-score field avoids a
composite index while still being far cheaper than streaming the whole collection.

Runs daily alongside fetch_mlb_lineups.py.
"""

import json
import os
import sys
import time

import statsapi

try:
    import firebase_admin
    from firebase_admin import credentials, firestore as fb_firestore
except ImportError:
    print('[Results] firebase-admin not installed; skipping.')
    sys.exit(0)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from game_common import commit_with_retry

_BATCH_LIMIT = 400   # leave headroom below Firestore's 500-write cap


def update_results():
    sa_json = os.environ.get('FIREBASE_SERVICE_ACCOUNT')
    if not sa_json:
        print('[Results] FIREBASE_SERVICE_ACCOUNT not set; skipping.')
        return

    try:
        cred = credentials.Certificate(json.loads(sa_json))
        app = firebase_admin.initialize_app(cred)
        db = fb_firestore.client()
    except Exception as exc:
        print(f'[Results] Firebase init failed (non-fatal): {exc}')
        return

    # Query only docs with no actual score yet (server-side), then narrow to MLB in Python.
    # Avoids streaming the whole collection; no composite index needed.
    try:
        all_games = db.collection('games').where('actualHomeScore', '==', None).stream()
        pending = [doc for doc in all_games if doc.to_dict().get('sport') == 'MLB']
    except Exception as exc:
        print(f'[Results] Firestore query failed (non-fatal): {exc}')
        firebase_admin.delete_app(app)
        return

    print(f'[Results] {len(pending)} pending MLB games to check.')

    batch = db.batch()
    batch_size = 0
    updated = 0

    for doc in pending:
        data = doc.to_dict()
        game_pk = data.get('gamePk')
        away = data.get('awayTeam', '?')
        home = data.get('homeTeam', '?')

        if not game_pk:
            print(f'  [Skip] {away} @ {home} — no gamePk stored.')
            continue

        try:
            result = statsapi.schedule(game_id=game_pk)
            time.sleep(0.1)
        except Exception as exc:
            print(f'  [Error] gamePk {game_pk}: {exc}')
            continue

        if not result:
            print(f'  [Skip] gamePk {game_pk} — no data returned.')
            continue

        game = result[0]
        status = game.get('status', '')

        if status not in ('Final', 'Game Over', 'Completed Early'):
            print(f'  [Pending] {away} @ {home} — {status}')
            continue

        home_score = game.get('home_score')
        away_score = game.get('away_score')

        if home_score is None or away_score is None:
            print(f'  [Skip] {away} @ {home} — scores missing in response.')
            continue

        batch.update(doc.reference, {
            'actualHomeScore': int(home_score),
            'actualAwayScore': int(away_score),
        })
        batch_size += 1
        updated += 1
        print(f'  [Staged] {away} @ {home}: {away_score}-{home_score}')

        if batch_size >= _BATCH_LIMIT:
            commit_with_retry(batch, 'mlb_results')
            batch = db.batch()
            batch_size = 0

    if batch_size > 0:
        commit_with_retry(batch, 'mlb_results')

    try:
        firebase_admin.delete_app(app)
    except Exception:
        pass
    print(f'[Results] Done. Updated {updated} game(s).')


if __name__ == '__main__':
    update_results()
