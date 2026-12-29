"""
Fetch actual NBA game scores from ESPN and update Firestore predictions.
Runs daily in job 1 (update-stats) so results appear independently of picks generation.

Uses batch reads (get_all) + WriteBatch so the entire update is 2 API calls
regardless of how many games there are, avoiding 429 quota errors.
"""

import json
import os
import sys
import time
import requests
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(__file__))
from game_common import (
    NBA_ABBREV_TO_NAME,
    nba_doc_id,
    batch_get_docs,
    commit_with_retry,
    update_freshness,
    derive_spread_edge,
)
import spread_archive

SA_JSON      = os.environ.get('FIREBASE_SERVICE_ACCOUNT', '')
LOOKBACK_DAYS = 7


def _maybe_add_spread_edge(d: dict, existing_data: dict) -> None:
    """If d has vegasSpread and the existing doc has predictions without spreadEdge, compute and add it.

    Called after vegasSpread is conditionally placed into d so both spread-backfill
    paths (scores-write and spread-only) go through one place.
    """
    if d.get('vegasSpread') is None:
        return
    if existing_data.get('spreadEdge') is not None:
        return  # already set by picks script — don't overwrite
    ph = existing_data.get('predictedHomeScore')
    pa = existing_data.get('predictedAwayScore')
    se = derive_spread_edge(ph, pa, d['vegasSpread']) if (ph is not None and pa is not None) else None
    if se is not None:
        d['spreadEdge'] = se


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
                home_name = NBA_ABBREV_TO_NAME.get(h_abbr)
                away_name = NBA_ABBREV_TO_NAME.get(a_abbr)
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
            fetch_errors += 1
            failed_dates.append(d)

    all_failed = (fetch_errors == LOOKBACK_DAYS)
    if failed_dates and not all_failed:
        print(f'::warning:: [NBA Results] Partial fetch failure — could not retrieve dates: {failed_dates}')
    print(f'[NBA Results] {len(games)} completed games found in last {LOOKBACK_DAYS} days.')
    return games, failed_dates, all_failed


def update_nba_results():
    if not SA_JSON:
        print('[NBA Results] FIREBASE_SERVICE_ACCOUNT not set — skipping.')
        return

    games, failed_dates, fetch_failed = fetch_completed_games()
    update_freshness('nba_results', len(games),
                     status='partial' if (failed_dates or fetch_failed) else 'ok')
    if not games:
        if fetch_failed:
            print('::error:: [NBA Results] All ESPN requests failed — exiting non-zero.')
            sys.exit(1)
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
    pairs    = [(nba_doc_id(g['homeTeam'], g['awayTeam'], g['gameDate']), g) for g in games]
    doc_refs = [db.collection('games').document(did) for did, _ in pairs]

    # Archive ESPN spreads before they disappear post-game
    arc_entries = {did: {'vegasSpread': g['vegasSpread']}
                   for did, g in pairs if g.get('vegasSpread') is not None}
    if arc_entries:
        spread_archive.merge(arc_entries)
    archive_on_disk = spread_archive.load()

    existing, failed_ids = batch_get_docs(db, doc_refs, label='NBA Results')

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
                # Backfill spread if picks script missed it; use archive when ESPN has dropped it
                if existing_data.get('vegasSpread') is None:
                    vs = g.get('vegasSpread')
                    if vs is None:
                        vs = archive_on_disk.get(doc_id, {}).get('vegasSpread')
                    if vs is not None:
                        update['vegasSpread'] = vs
                _maybe_add_spread_edge(update, existing_data)
                batch.update(doc_ref, update)
                batch_ops += 1
                updated   += 1
                print(f'  [Updated] {g["awayTeam"]} @ {g["homeTeam"]}: {g["awayScore"]}-{g["homeScore"]}')
            elif existing_data.get('vegasSpread') is None:
                # Scores already present but spread was never saved — backfill using ESPN or archive
                vs = g.get('vegasSpread')
                if vs is None:
                    vs = archive_on_disk.get(doc_id, {}).get('vegasSpread')
                if vs is not None:
                    spread_upd = {'vegasSpread': vs}
                    _maybe_add_spread_edge(spread_upd, existing_data)
                    batch.update(doc_ref, spread_upd)
                    batch_ops += 1
                    updated   += 1
                    print(f'  [Spread backfill] {g["awayTeam"]} @ {g["homeTeam"]}: spread={vs}')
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
            vs = g.get('vegasSpread')
            if vs is None:
                vs = archive_on_disk.get(doc_id, {}).get('vegasSpread')
            if vs is not None:
                doc_data['vegasSpread'] = vs
            batch.set(doc_ref, doc_data, merge=True)
            batch_ops += 1
            created   += 1
            print(f'  [Created] {g["awayTeam"]} @ {g["homeTeam"]}: {g["awayScore"]}-{g["homeScore"]}')

        if batch_ops >= 500:
            commit_with_retry(batch, 'NBA Results')
            batch     = db.batch()
            batch_ops = 0

    if batch_ops > 0:
        commit_with_retry(batch, 'NBA Results')

    try:
        firebase_admin.delete_app(app)
    except Exception:
        pass
    print(f'[NBA Results] Done. Updated {updated}, created {created} game(s).')


if __name__ == '__main__':
    update_nba_results()
