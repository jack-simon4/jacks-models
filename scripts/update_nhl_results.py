"""
Fetch NHL game scores from the NHL API and update Firestore predictions.
Runs daily to fill in actual scores for completed games so they appear
on the Results page.
"""

import json
import os
import sys
import time
import requests
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
from game_common import commit_with_retry, update_freshness

SA_JSON      = os.environ.get('FIREBASE_SERVICE_ACCOUNT', '')
SCORE_BASE   = 'https://api-web.nhle.com/v1/score'
LOOKBACK_DAYS = 3  # NHL games are keyed by game_id; 3 days is sufficient


def fetch_scores(date_str: str) -> tuple:
    """Return (games, had_error). had_error=True means the HTTP request itself failed."""
    try:
        resp = requests.get(f'{SCORE_BASE}/{date_str}', timeout=15)
        resp.raise_for_status()
        return resp.json().get('games', []), False
    except Exception as exc:
        print(f'[NHL Results] Score fetch error for {date_str}: {exc}')
        return [], True


def update_nhl_results():
    if not SA_JSON:
        print('[NHL Results] FIREBASE_SERVICE_ACCOUNT not set — skipping.')
        return

    now = datetime.now(timezone.utc)
    dates = [(now - timedelta(days=d)).strftime('%Y-%m-%d') for d in range(1, LOOKBACK_DAYS + 1)]

    # game_id → (home_score, away_score) for all final games
    score_lookup: dict = {}
    fetch_errors = 0
    failed_dates = []
    for date_str in dates:
        games, had_error = fetch_scores(date_str)
        if had_error:
            fetch_errors += 1
            failed_dates.append(date_str)
        for g in games:
            if g.get('gameState') in ('FINAL', 'OFF', 'CRIT'):
                gid = g.get('id')
                h   = (g.get('homeTeam') or {}).get('score')
                a   = (g.get('awayTeam') or {}).get('score')
                if gid and h is not None and a is not None:
                    score_lookup[gid] = (int(h), int(a))
    print(f'[NHL Results] {len(score_lookup)} final games found in the last {LOOKBACK_DAYS} days.')

    all_dates_failed = (fetch_errors == LOOKBACK_DAYS)
    if failed_dates and not all_dates_failed:
        print(f'::warning:: [NHL Results] Partial fetch failure — could not retrieve dates: {failed_dates}')
    update_freshness('nhl_results', len(score_lookup),
                     status='partial' if (failed_dates or all_dates_failed) else 'ok')

    if not score_lookup:
        if all_dates_failed:
            print('::error:: [NHL Results] All NHL API requests failed — exiting non-zero.')
            sys.exit(1)
        print('[NHL Results] No completed games — nothing to update.')
        return

    try:
        import firebase_admin
        from firebase_admin import credentials, firestore as fb_firestore
    except ImportError:
        print('[NHL Results] firebase-admin not installed — skipping.')
        return

    try:
        cred = credentials.Certificate(json.loads(SA_JSON))
        app  = firebase_admin.initialize_app(cred, name='nhl_results')
        db   = fb_firestore.client(app)

        from google.cloud.firestore_v1.base_query import FieldFilter
        pending = list(
            db.collection('games')
                .where(filter=FieldFilter('sport', '==', 'NHL'))
                .where(filter=FieldFilter('actualHomeScore', '==', None))
                .stream()
        )
        print(f'[NHL Results] {len(pending)} pending NHL games in Firestore.')

        batch     = db.batch()
        batch_ops = 0
        updated   = 0
        for doc in pending:
            data = doc.to_dict()
            gid  = data.get('gameId')
            if gid in score_lookup:
                h_score, a_score = score_lookup[gid]
                batch.update(doc.reference, {
                    'actualHomeScore': h_score,
                    'actualAwayScore': a_score,
                })
                batch_ops += 1
                updated   += 1
                print(f'  [Updated] {data.get("awayTeam")} @ {data.get("homeTeam")}: {a_score}-{h_score}')
                if batch_ops >= 500:
                    commit_with_retry(batch, 'NHL Results')
                    batch     = db.batch()
                    batch_ops = 0

        if batch_ops > 0:
            commit_with_retry(batch, 'NHL Results')

        firebase_admin.delete_app(app)
        print(f'[NHL Results] Done. Updated {updated} game(s).')
    except Exception as exc:
        print(f'[NHL Results] Firestore error: {exc}')


if __name__ == '__main__':
    update_nhl_results()
