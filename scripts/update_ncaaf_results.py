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
from game_common import ncaaf_doc_id, batch_get_docs, commit_with_retry, update_freshness

CFBD_API_KEY = os.environ.get('CFBD_API_KEY', '')
SA_JSON      = os.environ.get('FIREBASE_SERVICE_ACCOUNT', '')
CFBD_BASE    = 'https://api.collegefootballdata.com'

SCHEDULE_CACHE_PATH = os.path.join(os.path.dirname(__file__), 'ncaaf-schedule-cache.json')
NCAAF_BACKFILL      = os.environ.get('NCAAF_BACKFILL', '').lower() == 'true'

_cfbd_paused     = False   # set to True after first 429
_cfbd_call_count = 0       # printed at end of run

# CFBD team names whose ESPN location differs
_CFBD_TO_ESPN = {
    'ole miss':          'mississippi',
    'miami (oh)':        'miami',
    'louisiana monroe':  'louisiana monroe',
    'massachusetts':     'massachusetts',
    'connecticut':       'connecticut',
}


def _cfbd_to_espn(name: str) -> str:
    return _CFBD_TO_ESPN.get(name.lower().strip(), name.lower().strip())


def _log_cfbd_error(resp, path: str) -> None:
    rl = {k: v for k, v in resp.headers.items()
          if k.lower().startswith('x-ratelimit') or k.lower() == 'retry-after'}
    print(f'[NCAAF Results] CFBD HTTP {resp.status_code} ← {path}')
    print(f'[NCAAF Results] Body: {resp.text[:300]}')
    if rl:
        print(f'[NCAAF Results] Rate-limit headers: {rl}')


def _cfbd_get(path: str, params: dict) -> tuple:
    """Return (data, had_error). On 429: sets _cfbd_paused, returns ([], True)."""
    global _cfbd_paused, _cfbd_call_count
    if _cfbd_paused:
        return [], True
    _cfbd_call_count += 1
    headers = {'Authorization': f'Bearer {CFBD_API_KEY}'}
    try:
        resp = requests.get(f'{CFBD_BASE}{path}', params=params, headers=headers, timeout=15)
        if resp.status_code == 429:
            _cfbd_paused = True
            _log_cfbd_error(resp, path)
            print('::warning:: [NCAAF Results] 429 — stopping all CFBD calls for this run.')
            return [], True
        if resp.status_code != 200:
            _log_cfbd_error(resp, path)
            return [], True
        return (resp.json() if isinstance(resp.json(), list) else []), False
    except Exception as exc:
        print(f'[NCAAF Results] CFBD {path} error: {exc}')
        return [], True


def _load_schedule_cache() -> list | None:
    """Return games list from cache, or None if absent/empty."""
    try:
        with open(SCHEDULE_CACHE_PATH, encoding='utf-8') as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    games = data.get('games') or []
    if not games:
        return None
    print(f'[NCAAF Results] Loaded {len(games)} games from schedule cache.')
    return games


def _fetch_scores_espn(games_in_cache: list) -> dict:
    """Return {cfbd_game_id: {homeScore, awayScore}} from ESPN scoreboard.

    Matches ESPN completed events to cached CFBD games by normalized team
    name + date (YYYY-MM-DD).  Unmatched events are silently skipped.
    """
    lookup = {}
    for g in games_in_cache:
        home = _cfbd_to_espn(g.get('homeTeam') or g.get('home_team', ''))
        away = _cfbd_to_espn(g.get('awayTeam') or g.get('away_team', ''))
        date = (g.get('startDate') or g.get('start_date', ''))[:10]
        gid  = g.get('id')
        if home and away and date and gid is not None:
            lookup[(home, away, date)] = gid

    if not lookup:
        return {}

    scores = {}
    urls = [
        # Current regular-season week
        ('https://site.api.espn.com/apis/site/v2/sports/football'
         '/college-football/scoreboard?groups=80&limit=300&seasontype=2'),
        # Postseason / bowl games
        ('https://site.api.espn.com/apis/site/v2/sports/football'
         '/college-football/scoreboard?limit=300&seasontype=3'),
    ]
    for url in urls:
        try:
            resp = requests.get(url, timeout=15, headers={'User-Agent': 'Mozilla/5.0'})
            if resp.status_code != 200:
                print(f'[NCAAF Results ESPN] HTTP {resp.status_code}')
                continue
            for event in resp.json().get('events', []):
                comp = (event.get('competitions') or [{}])[0]
                if not (comp.get('status') or {}).get('type', {}).get('completed', False):
                    continue
                competitors = comp.get('competitors', [])
                if len(competitors) < 2:
                    continue
                home_c = next((c for c in competitors if c.get('homeAway') == 'home'), None)
                away_c = next((c for c in competitors if c.get('homeAway') == 'away'), None)
                if not home_c or not away_c:
                    continue
                h_loc = (home_c.get('team') or {}).get('location', '').lower().strip()
                a_loc = (away_c.get('team') or {}).get('location', '').lower().strip()
                date  = event.get('date', '')[:10]
                gid   = lookup.get((h_loc, a_loc, date))
                if gid is None:
                    continue
                try:
                    h_pts = int(home_c.get('score', 0))
                    a_pts = int(away_c.get('score', 0))
                except (ValueError, TypeError):
                    continue
                scores[gid] = {'homeScore': h_pts, 'awayScore': a_pts}
        except Exception as exc:
            print(f'[NCAAF Results ESPN] Error: {exc}')
        time.sleep(0.2)

    print(f'[NCAAF Results] ESPN: matched scores for {len(scores)} games.')
    return scores


def _write_scores_to_firestore(games: list) -> None:
    """Batch-write actual scores to Firestore. games = [{gameId, homeScore, awayScore}]."""
    if not SA_JSON:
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

    pairs    = [(ncaaf_doc_id(g['gameId']), g) for g in games]
    doc_refs = [db.collection('games').document(did) for did, _ in pairs]

    existing, _ = batch_get_docs(db, doc_refs, label='NCAAF Results')

    batch     = db.batch()
    batch_ops = 0
    updated   = 0

    for doc_id, g in pairs:
        snap = existing.get(doc_id)
        if not (snap and snap.exists):
            continue
        if snap.to_dict().get('actualHomeScore') is not None:
            continue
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


def current_week(now: datetime) -> int:
    # Bowl games in Jan belong to the prior season — use season year, not calendar year.
    season_year = now.year if now.month >= 8 else now.year - 1
    start       = datetime(season_year, 8, 24, tzinfo=timezone.utc)
    return max(1, (now - start).days // 7)


def fetch_completed_games() -> tuple:
    """Return (games, failed_weeks, all_failed).

    failed_weeks: list of week numbers where every CFBD request variant errored.
    all_failed:   True only when every request across all weeks errored.
    """
    if not CFBD_API_KEY:
        print('[NCAAF Results] CFBD_API_KEY not set — skipping.')
        return [], [], False  # not a fetch failure; just a no-op environment

    now  = datetime.now(timezone.utc)
    year = now.year if now.month >= 8 else now.year - 1
    week = current_week(now)
    weeks_to_check = [w for w in range(max(1, week - 2), week + 2)]

    games           = []
    seen            = set()
    total_requests  = 0
    request_errors  = 0
    failed_weeks    = []

    for w in weeks_to_check:
        week_errors   = 0
        week_got_data = False
        param_list    = [
            {'year': year, 'week': w, 'seasonType': 'regular', 'classification': 'fbs'},
            {'year': year, 'week': w, 'seasonType': 'regular'},
            {'year': year, 'week': w},
        ]
        for params in param_list:
            total_requests += 1
            raw, had_error = _cfbd_get('/games', params)
            if had_error:
                request_errors += 1
                week_errors    += 1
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
                week_got_data = True
                break  # got results for this week
            time.sleep(0.2)
        if week_errors == len(param_list) and not week_got_data:
            failed_weeks.append(w)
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
    if failed_weeks and not all_failed:
        print(f'::warning:: [NCAAF Results] Partial fetch failure — could not retrieve weeks: {failed_weeks}')
    print(f'[NCAAF Results] {len(games)} completed games found.')
    return games, failed_weeks, all_failed


def update_ncaaf_results():
    if not SA_JSON:
        print('[NCAAF Results] FIREBASE_SERVICE_ACCOUNT not set — skipping.')
        return

    # Normal day: ESPN scores matched to schedule cache — zero CFBD calls
    if not NCAAF_BACKFILL:
        cached_games = _load_schedule_cache()
        if cached_games is not None:
            scores_map = _fetch_scores_espn(cached_games)
            games_to_write = [
                {'gameId': gid, 'homeScore': v['homeScore'], 'awayScore': v['awayScore']}
                for gid, v in scores_map.items()
            ]
            update_freshness('ncaaf_results', len(games_to_write), status='ok')
            if games_to_write:
                _write_scores_to_firestore(games_to_write)
            else:
                print('[NCAAF Results] No completed games found via ESPN — nothing to update.')
            return
        print('[NCAAF Results] No schedule cache — falling back to CFBD.')

    # Backfill or no-cache: fetch completed game scores from CFBD
    games, failed_weeks, fetch_failed = fetch_completed_games()
    if _cfbd_paused:
        update_freshness('ncaaf_results', 0, status='stale_kept')
        print('[NCAAF Results] CFBD rate-limited — keeping existing results unchanged.')
        return
    update_freshness('ncaaf_results', len(games),
                     status='partial' if (failed_weeks or fetch_failed) else 'ok')
    if not games:
        if fetch_failed:
            print('::error:: [NCAAF Results] All CFBD requests failed — exiting non-zero.')
            sys.exit(1)
        print('[NCAAF Results] No completed games — nothing to update.')
        return

    _write_scores_to_firestore(games)


if __name__ == '__main__':
    update_ncaaf_results()
    print(f'[NCAAF Results] CFBD calls this run: {_cfbd_call_count}')
