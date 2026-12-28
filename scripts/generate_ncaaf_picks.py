"""
Generate NCAAF top picks for upcoming games and write ncaaf-picks.json.
Also saves predictions and actual scores to Firestore so they appear on
the Results page.

Uses NCAAF-Stats.csv (built by fetch_ncaaf_stats.py) for team ratings
and the CFBD API for the upcoming/completed game schedule.

Model is a direct Python port of the TypeScript NCAAF case in
ScoreboardComponent.runSimulation().

Output: src/assets/ncaaf-picks.json
"""

import json
import math
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

sys.path.insert(0, os.path.dirname(__file__))
import spread_archive

API_KEY    = os.environ.get('CFBD_API_KEY', '')
SA_JSON    = os.environ.get('FIREBASE_SERVICE_ACCOUNT', '')
BASE       = 'https://api.collegefootballdata.com'
ASSETS     = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'src', 'assets'))
STATS_PATH = os.path.join(ASSETS, 'NCAAF-Stats.csv')
OUTPUT     = os.path.join(ASSETS, 'ncaaf-picks.json')

# Maps CFBD API team names → NCAAF-Stats.csv team names (inverse of fetch_ncaaf_stats.TEAM_NAME_MAP)
CFBD_TO_CSV: dict[str, str] = {
    'Appalachian State':    'App State',
    'Arizona State':        'Arizona St',
    'Arkansas State':       'Arkansas St',
    'Ball State':           'Ball St',
    'Boise State':          'Boise St',
    'Central Michigan':     'C Michigan',
    'Coastal Carolina':     'Coastal Car',
    'Colorado State':       'Colorado St',
    'East Carolina':        'E Carolina',
    'Eastern Michigan':     'E Michigan',
    'Florida International':'Florida Intl',
    'Florida State':        'Florida St',
    'Fresno State':         'Fresno St',
    'Georgia Southern':     'Georgia So',
    'Georgia State':        'Georgia St',
    'Hawaii':               "Hawai'i",
    'Iowa State':           'Iowa St',
    'James Madison':        'J Madison',
    'Jacksonville State':   'Jacksonville St',
    'Kansas State':         'Kansas St',
    'Kennesaw State':       'Kennesaw St',
    'Kent State':           'Kent St',
    'Miami (OH)':           'Miami OH',
    'Michigan State':       'Michigan St',
    'Middle Tennessee':     'Middle Tenn',
    'Ole Miss':             'Mississippi',
    'Mississippi State':    'Mississippi St',
    'Missouri State':       'Missouri St',
    'Northern Illinois':    'N Illinois',
    'North Texas':          'N Texas',
    'New Mexico State':     'New Mexico St',
    'Ohio State':           'Ohio St',
    'Oklahoma State':       'Oklahoma St',
    'Oregon State':         'Oregon St',
    'Penn State':           'Penn St',
    'Sam Houston State':    'Sam Houston',
    'South Alabama':        'S Alabama',
    'South Florida':        'S Florida',
    'Southern Mississippi': 'Southern Miss',
    'San Diego State':      'San Diego St',
    'San Jose State':       'San Jose St',
    'Texas State':          'Texas St',
    'Connecticut':          'UConn',
    'Louisiana Monroe':     'UL Monroe',
    'Massachusetts':        'UMass',
    'Utah State':           'Utah St',
    'Western Kentucky':     'W Kentucky',
    'Western Michigan':     'W Michigan',
    'Washington State':     'Washington St',
}


def load_stats() -> dict:
    """Parse NCAAF-Stats.csv by column position (has duplicate 'Last 3' headers)."""
    stats = {}
    if not os.path.exists(STATS_PATH):
        print('[NCAAF] NCAAF-Stats.csv not found.')
        return stats
    with open(STATS_PATH, encoding='utf-8') as f:
        lines = f.read().strip().split('\n')
    for line in lines[1:]:
        parts = line.split(',')
        if len(parts) < 19:
            continue
        try:
            team = parts[0].strip()
            stats[team] = {
                'oRating':    float(parts[2]),
                'dRating':    float(parts[3]),
                'wYdsPlay':   float(parts[6]),
                'wdYdsPlay':  float(parts[9]),
                'wYdsPt':     float(parts[12]),
                'wdYdsPt':    float(parts[15]),
                'PlaysGame':  float(parts[16]),
                'dPlaysGame': float(parts[17]),
                'HomeAdv':    float(parts[18]),
            }
        except (ValueError, IndexError):
            pass
    print(f'[NCAAF] Loaded stats for {len(stats)} teams.')
    return stats


def simulate(home: dict, away: dict) -> tuple[float, float]:
    """Port of the TypeScript NCAAF model formula."""
    home_adv = home['HomeAdv'] / 2
    home_score = (
        (0.5 * home['wYdsPlay'] * away['dRating'] + 0.5 * away['wdYdsPlay'] * home['oRating'])
        * (home['PlaysGame'] * (away['dPlaysGame'] / 68))
        / ((away['wdYdsPt'] + home['wYdsPt']) / 2)
        + home_adv + 1.74
    )
    away_score = (
        (0.5 * away['wYdsPlay'] * home['dRating'] + 0.5 * home['wdYdsPlay'] * away['oRating'])
        * (away['PlaysGame'] * (home['dPlaysGame'] / 68))
        / ((home['wdYdsPt'] + away['wYdsPt']) / 2)
        - home_adv + 1.74
    )
    return round(home_score, 2), round(away_score, 2)


def win_prob(diff: float) -> float:
    return round(1 / (1 + math.exp(-0.12 * diff)), 3)


def confidence_label(edge: float) -> str:
    if edge >= 0.18: return 'Elite'
    if edge >= 0.10: return 'Strong'
    if edge >= 0.05: return 'Lean'
    return ''


def fetch_schedule(year: int, weeks: list) -> list:
    if not API_KEY:
        print('[NCAAF] CFBD_API_KEY not set — no schedule available.')
        return []
    headers = {'Authorization': f'Bearer {API_KEY}'}
    games   = []
    seen    = set()
    for week in weeks:
        fetched = False
        for params in [
            {'year': year, 'week': week, 'seasonType': 'regular', 'classification': 'fbs'},
            {'year': year, 'week': week, 'seasonType': 'regular'},
            {'year': year, 'week': week},
        ]:
            try:
                resp = requests.get(f'{BASE}/games', params=params, headers=headers, timeout=15)
                if resp.status_code == 200:
                    batch = resp.json()
                    if not isinstance(batch, list):
                        print(f'[NCAAF] w{week} unexpected API response type: {str(batch)[:200]}')
                        break
                    if batch:
                        added = 0
                        for g in batch:
                            gid = g.get('id')
                            if gid not in seen:
                                seen.add(gid)
                                games.append(g)
                                added += 1
                        param_keys = '+'.join(k for k in params if k not in ('year', 'week'))
                        print(f'[NCAAF] w{week} ({param_keys}): {len(batch)} games, {added} new')
                        fetched = True
                        break  # Only break when we actually got games
                    else:
                        param_keys = '+'.join(k for k in params if k not in ('year', 'week'))
                        print(f'[NCAAF] w{week} ({param_keys}): empty — trying next params')
                else:
                    print(f'[NCAAF] w{week} HTTP {resp.status_code} ({params}): {resp.text[:200]}')
            except Exception as exc:
                print(f'[NCAAF] w{week} error: {exc}')
                break
            time.sleep(0.3)
        if not fetched:
            print(f'[NCAAF] w{week}: no games returned for {year}.')
        time.sleep(0.2)

    # Also fetch postseason (bowl games + CFP) — not part of the regular-season week schedule
    try:
        resp = requests.get(f'{BASE}/games',
                            params={'year': year, 'seasonType': 'postseason'},
                            headers=headers, timeout=15)
        if resp.status_code == 200:
            post_added = 0
            for g in resp.json():
                gid = g.get('id')
                if gid not in seen:
                    seen.add(gid)
                    games.append(g)
                    post_added += 1
            print(f'[NCAAF] postseason: {post_added} games')
        else:
            print(f'[NCAAF] postseason HTTP {resp.status_code}')
    except Exception as exc:
        print(f'[NCAAF] postseason fetch error: {exc}')

    print(f'[NCAAF] Fetched {len(games)} total games (regular + postseason).')
    return games


def fetch_schedule_espn(weeks: list) -> list:
    """Fallback schedule source using ESPN's public CFB API (no key required).
    Returns games in a dict format compatible with generate_ncaaf_picks expectations."""
    games = []
    seen  = set()
    for week in weeks:
        url = (f'https://site.api.espn.com/apis/site/v2/sports/football'
               f'/college-football/scoreboard?groups=80&limit=300&week={week}&seasontype=2')
        try:
            resp = requests.get(url, timeout=15, headers={'User-Agent': 'Mozilla/5.0'})
            if resp.status_code != 200:
                print(f'[NCAAF ESPN] w{week} HTTP {resp.status_code}')
                continue
            added = 0
            for event in resp.json().get('events', []):
                eid = event.get('id')
                if eid in seen:
                    continue
                seen.add(eid)
                comp        = (event.get('competitions') or [{}])[0]
                competitors = comp.get('competitors', [])
                if len(competitors) < 2:
                    continue
                home_c = next((c for c in competitors if c.get('homeAway') == 'home'), None)
                away_c = next((c for c in competitors if c.get('homeAway') == 'away'), None)
                if not home_c or not away_c:
                    continue
                is_final = (comp.get('status') or {}).get('type', {}).get('completed', False)
                h_pts = a_pts = None
                if is_final:
                    try:
                        h_pts = int(home_c.get('score', 0))
                        a_pts = int(away_c.get('score', 0))
                    except (ValueError, TypeError):
                        pass
                games.append({
                    'id':         eid,
                    'homeTeam':   (home_c.get('team') or {}).get('location', ''),
                    'awayTeam':   (away_c.get('team') or {}).get('location', ''),
                    'startDate':  event.get('date', ''),
                    'homePoints': h_pts,
                    'awayPoints': a_pts,
                })
                added += 1
            if added:
                print(f'[NCAAF ESPN] w{week}: {added} games')
            time.sleep(0.3)
        except Exception as exc:
            print(f'[NCAAF ESPN] w{week} error: {exc}')

    # Also fetch postseason (seasontype=3) — bowl games and CFP
    try:
        url = ('https://site.api.espn.com/apis/site/v2/sports/football'
               '/college-football/scoreboard?limit=300&seasontype=3')
        resp = requests.get(url, timeout=15, headers={'User-Agent': 'Mozilla/5.0'})
        if resp.status_code == 200:
            added = 0
            for event in resp.json().get('events', []):
                eid = event.get('id')
                if eid in seen:
                    continue
                seen.add(eid)
                comp        = (event.get('competitions') or [{}])[0]
                competitors = comp.get('competitors', [])
                if len(competitors) < 2:
                    continue
                home_c = next((c for c in competitors if c.get('homeAway') == 'home'), None)
                away_c = next((c for c in competitors if c.get('homeAway') == 'away'), None)
                if not home_c or not away_c:
                    continue
                is_final = (comp.get('status') or {}).get('type', {}).get('completed', False)
                h_pts = a_pts = None
                if is_final:
                    try:
                        h_pts = int(home_c.get('score', 0))
                        a_pts = int(away_c.get('score', 0))
                    except (ValueError, TypeError):
                        pass
                games.append({
                    'id':         eid,
                    'homeTeam':   (home_c.get('team') or {}).get('location', ''),
                    'awayTeam':   (away_c.get('team') or {}).get('location', ''),
                    'startDate':  event.get('date', ''),
                    'homePoints': h_pts,
                    'awayPoints': a_pts,
                })
                added += 1
            if added:
                print(f'[NCAAF ESPN] postseason: {added} games')
    except Exception as exc:
        print(f'[NCAAF ESPN] postseason error: {exc}')

    print(f'[NCAAF ESPN] Fetched {len(games)} total games.')
    return games


def current_ncaaf_weeks(now: datetime) -> list:
    """Return all weeks from 1 through next_week.
    Fetching all completed weeks ensures Firestore captures every finished game,
    not just the rolling 3-week window, so the Results page fills in correctly."""
    start_of_week0 = datetime(now.year, 8, 24, tzinfo=timezone.utc)
    days_in        = max(0, (now - start_of_week0).days)
    current_week   = days_in // 7
    next_week      = current_week + 1
    return list(range(1, next_week + 1))


def save_to_firestore(games_data: list):
    """Save/update NCAAF game predictions and actual scores in Firestore."""
    if not SA_JSON:
        print('[NCAAF] FIREBASE_SERVICE_ACCOUNT not set — skipping Firestore.')
        return
    try:
        import firebase_admin
        from firebase_admin import credentials, firestore as fb_firestore
    except ImportError:
        print('[NCAAF] firebase-admin not installed — skipping Firestore.')
        return

    # ── 1. Always update spread archive (independent of Firestore availability) ─
    archive_entries = {}
    for entry in games_data:
        doc_id = f'ncaaf_{entry["gameId"]}'
        if entry.get('actualHomeScore') is None and entry.get('vegasSpread') is not None:
            arc = {'vegasSpread': entry['vegasSpread']}
            if entry.get('spreadEdge') is not None:
                arc['spreadEdge'] = entry['spreadEdge']
            archive_entries[doc_id] = arc
    spread_archive.merge(archive_entries)

    try:
        cred = credentials.Certificate(json.loads(SA_JSON))
        app  = firebase_admin.initialize_app(cred, name='ncaaf_picks')
        db   = fb_firestore.client(app)

        created = updated = skipped = 0

        # Phase 1: build (doc_id, doc_ref, entry) tuples
        pairs = []
        for entry in games_data:
            doc_id  = f'ncaaf_{entry["gameId"]}'
            doc_ref = db.collection('games').document(doc_id)
            pairs.append((doc_id, doc_ref, entry))

        # Phase 2: batch-read all existing docs in chunks (avoid 429 quota exhaustion)
        existing   = {}
        failed_ids = set()  # doc IDs whose batch-read chunk failed — skip to prevent overwrite
        all_refs   = [doc_ref for _, doc_ref, _ in pairs]
        chunk_size = 25
        for i in range(0, len(all_refs), chunk_size):
            chunk   = all_refs[i:i + chunk_size]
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
                        print(f'[NCAAF Picks] 429 on batch read — retrying in {wait}s...')
                        time.sleep(wait)
                    else:
                        print(f'[NCAAF Picks] Batch read error: {exc}')
                        break
            if not success:
                for ref in chunk:
                    failed_ids.add(ref.id)
            time.sleep(0.3)

        # Phase 3: process each entry using the pre-fetched snapshot
        for doc_id, doc_ref, entry in pairs:
            snap        = existing.get(doc_id)
            if doc_id in failed_ids:
                skipped += 1
                continue
            actual_home = entry.get('actualHomeScore')
            actual_away = entry.get('actualAwayScore')
            pred_fields = {
                'predictedHomeScore': entry['predictedHomeScore'],
                'predictedAwayScore': entry['predictedAwayScore'],
                'pick':               entry.get('pick', ''),
                'winProb':            entry.get('winProb', 0),
                'confidence':         entry.get('confidence', ''),
                'vegasSpread':        entry.get('vegasSpread'),
                'spreadEdge':         entry.get('spreadEdge'),
            }

            if snap and snap.exists:
                existing_data = snap.to_dict()
                if actual_home is not None and existing_data.get('actualHomeScore') is None:
                    # Game just finished — write actual scores and freeze the prediction
                    doc_ref.update({
                        'actualHomeScore': actual_home,
                        'actualAwayScore': actual_away,
                    })
                    print(f'  [Updated] {entry["awayTeam"]} @ {entry["homeTeam"]}: {actual_away}-{actual_home}')
                    updated += 1
                elif existing_data.get('actualHomeScore') is None:
                    # Game not yet played — refresh prediction but never overwrite a stored
                    # spread with None (ESPN may not publish odds for games 2+ days out).
                    update = {k: v for k, v in pred_fields.items()
                              if k not in ('vegasSpread', 'spreadEdge')}
                    if entry.get('vegasSpread') is not None:
                        update['vegasSpread'] = entry['vegasSpread']
                        if entry.get('spreadEdge') is not None:
                            update['spreadEdge'] = entry['spreadEdge']
                    doc_ref.update(update)
                    updated += 1
                elif existing_data.get('predictedHomeScore') is None:
                    # Completed game missing prediction (results script ran first) — backfill
                    # Recover spread from archive if CFBD/ESPN has already dropped it post-game.
                    backfill = {k: v for k, v in pred_fields.items()
                                if k not in ('vegasSpread', 'spreadEdge')}
                    if existing_data.get('vegasSpread') is None:
                        vs = entry.get('vegasSpread')
                        se = entry.get('spreadEdge')
                        if vs is None:
                            arch = archive_entries.get(doc_id) or spread_archive.load().get(doc_id, {})
                            vs   = arch.get('vegasSpread')
                            se   = arch.get('spreadEdge')
                        if vs is not None:
                            backfill['vegasSpread'] = vs
                            if se is not None:
                                backfill['spreadEdge'] = se
                    doc_ref.update(backfill)
                    print(f'  [Backfill] {entry["awayTeam"]} @ {entry["homeTeam"]}')
                    updated += 1
                else:
                    # Both predictions and actual scores present — restore spread from archive
                    # if it was never saved.
                    if existing_data.get('vegasSpread') is None:
                        arch = archive_entries.get(doc_id) or spread_archive.load().get(doc_id, {})
                        vs   = arch.get('vegasSpread')
                        if vs is not None:
                            spread_update = {'vegasSpread': vs}
                            if arch.get('spreadEdge') is not None:
                                spread_update['spreadEdge'] = arch['spreadEdge']
                            doc_ref.update(spread_update)
                            updated += 1
                        else:
                            skipped += 1
                    else:
                        skipped += 1
            else:
                doc_data = {
                    'sport':              'NCAAF',
                    'homeTeam':           entry['homeTeam'],
                    'awayTeam':           entry['awayTeam'],
                    'predictedHomeScore': entry['predictedHomeScore'],
                    'predictedAwayScore': entry['predictedAwayScore'],
                    'pick':               entry.get('pick', ''),
                    'winProb':            entry.get('winProb', 0),
                    'confidence':         entry.get('confidence', ''),
                    'gameTime':           entry.get('gameTime', ''),
                    'gameDate':           entry.get('gameTime', '')[:10],
                    'timestamp':          fb_firestore.SERVER_TIMESTAMP,
                }
                if actual_home is not None:
                    doc_data['actualHomeScore'] = actual_home
                    doc_data['actualAwayScore'] = actual_away
                if entry.get('vegasSpread') is not None:
                    doc_data['vegasSpread'] = entry['vegasSpread']
                    if entry.get('spreadEdge') is not None:
                        doc_data['spreadEdge'] = entry['spreadEdge']
                doc_ref.set(doc_data, merge=True)
                label = f'{actual_away}-{actual_home}' if actual_home is not None else 'upcoming'
                print(f'  [Saved] {entry["awayTeam"]} @ {entry["homeTeam"]} ({label})')
                created += 1

        firebase_admin.delete_app(app)
        print(f'[NCAAF] Firestore: {created} created, {updated} updated, {skipped} skipped.')
    except Exception as exc:
        print(f'[NCAAF] Firestore error: {exc}')


def load_lines(year: int, weeks: list) -> dict:
    """Returns {game_id: vegasHomeMargin} — positive = home favored.
    Calls CFBD /lines; negative CFBD spread means home is favorite."""
    if not API_KEY:
        return {}
    headers   = {'Authorization': f'Bearer {API_KEY}'}
    lines_map = {}
    for week in weeks:
        try:
            resp = requests.get(
                f'{BASE}/lines',
                params={'year': year, 'week': week, 'seasonType': 'regular'},
                headers=headers, timeout=15,
            )
            if resp.status_code != 200:
                continue
            for game in resp.json():
                gid   = game.get('id')
                lines = game.get('lines') or []
                # Prefer consensus line; fall back to first available
                for line in sorted(lines, key=lambda l: (l.get('provider', '') != 'consensus')):
                    s = line.get('spread')
                    if s is not None:
                        try:
                            # CFBD: negative spread = home favorite → our convention: positive
                            lines_map[gid] = round(-float(s), 1)
                            break
                        except (ValueError, TypeError):
                            pass
        except Exception as exc:
            print(f'[NCAAF] Lines w{week}: {exc}')
        time.sleep(0.2)

    # Also load postseason lines (bowl games + CFP)
    try:
        resp = requests.get(
            f'{BASE}/lines',
            params={'year': year, 'seasonType': 'postseason'},
            headers=headers, timeout=15,
        )
        if resp.status_code == 200:
            post_lines = 0
            for game in resp.json():
                gid   = game.get('id')
                if gid in lines_map:
                    continue
                lines = game.get('lines') or []
                for line in sorted(lines, key=lambda l: (l.get('provider', '') != 'consensus')):
                    s = line.get('spread')
                    if s is not None:
                        try:
                            lines_map[gid] = round(-float(s), 1)
                            post_lines += 1
                            break
                        except (ValueError, TypeError):
                            pass
            print(f'[NCAAF] Postseason lines: {post_lines} games')
    except Exception as exc:
        print(f'[NCAAF] Postseason lines error: {exc}')

    print(f'[NCAAF] Loaded Vegas lines for {len(lines_map)} games.')
    return lines_map


# CFBD API team names that differ from ESPN's location field (lowercase keys)
_CFBD_TO_ESPN_LOCATION = {
    'ole miss':          'mississippi',
    'miami (oh)':        'miami',
    'louisiana monroe':  'louisiana monroe',
    'massachusetts':     'massachusetts',
    'connecticut':       'connecticut',
}


def _cfbd_name_to_espn(cfbd_name: str) -> str:
    lower = cfbd_name.lower().strip()
    return _CFBD_TO_ESPN_LOCATION.get(lower, lower)


def load_espn_lines_ncaaf() -> dict:
    """Fetch ESPN CFB odds as a fallback for CFBD /lines.
    Returns {(home_loc_lower, away_loc_lower): vegasSpread} — positive = home favored."""
    odds = {}
    urls = [
        # Current regular-season week (no week param → ESPN returns current week)
        ('https://site.api.espn.com/apis/site/v2/sports/football'
         '/college-football/scoreboard?groups=80&limit=300&seasontype=2'),
        # Bowl games / postseason
        ('https://site.api.espn.com/apis/site/v2/sports/football'
         '/college-football/scoreboard?limit=300&seasontype=3'),
    ]
    for url in urls:
        try:
            resp = requests.get(url, timeout=15, headers={'User-Agent': 'Mozilla/5.0'})
            if resp.status_code != 200:
                continue
            for event in resp.json().get('events', []):
                comp        = (event.get('competitions') or [{}])[0]
                competitors = comp.get('competitors', [])
                if len(competitors) < 2:
                    continue
                home_c = next((c for c in competitors if c.get('homeAway') == 'home'), None)
                away_c = next((c for c in competitors if c.get('homeAway') == 'away'), None)
                if not home_c or not away_c:
                    continue
                odds_list = comp.get('odds') or []
                if not odds_list:
                    continue
                raw = odds_list[0].get('spread')
                if raw is None:
                    continue
                try:
                    # ESPN: negative spread = home favorite → our convention: positive
                    spread = round(-float(raw), 1)
                except (ValueError, TypeError):
                    continue
                h_loc = (home_c.get('team') or {}).get('location', '').lower().strip()
                a_loc = (away_c.get('team') or {}).get('location', '').lower().strip()
                if h_loc and a_loc:
                    odds[(h_loc, a_loc)] = spread
        except Exception as exc:
            print(f'[NCAAF ESPN Lines] {exc}')
        time.sleep(0.2)
    print(f'[NCAAF ESPN Lines] Loaded odds for {len(odds)} games.')
    return odds


def generate_ncaaf_picks():
    stats = load_stats()
    if not stats:
        with open(OUTPUT, 'w', encoding='utf-8') as f:
            json.dump([], f)
        return

    now        = datetime.now(timezone.utc)
    year       = now.year if now.month >= 8 else now.year - 1
    weeks      = current_ncaaf_weeks(now)
    games      = fetch_schedule(year, weeks)
    if not games:
        print('[NCAAF] CFBD returned no games — trying ESPN fallback.')
        games = fetch_schedule_espn(weeks)
    if not games:
        print('[NCAAF] No games from any source — keeping existing picks unchanged.')
        return
    lines_map  = load_lines(year, weeks)
    espn_lines = load_espn_lines_ncaaf()
    window_end = now + timedelta(days=10)

    picks          = []   # upcoming games with clear edge → ncaaf-picks.json
    firestore_data = []  # all simulatable games → Firestore
    skipped        = 0
    missing_teams  = set()

    for g in games:
        game_id   = g.get('id')
        # CFBD API uses camelCase in newer responses; fall back to snake_case for compat
        start_raw = g.get('startDate') or g.get('start_date', '')
        home_raw  = g.get('homeTeam') or g.get('home_team', '')
        away_raw  = g.get('awayTeam') or g.get('away_team', '')
        home      = CFBD_TO_CSV.get(home_raw, home_raw)
        away      = CFBD_TO_CSV.get(away_raw, away_raw)
        h_pts     = g['homePoints'] if 'homePoints' in g else g.get('home_points')
        a_pts     = g['awayPoints'] if 'awayPoints' in g else g.get('away_points')

        h_stats = stats.get(home)
        a_stats = stats.get(away)
        if not h_stats or not a_stats:
            if not h_stats: missing_teams.add(home)
            if not a_stats: missing_teams.add(away)
            skipped += 1
            continue

        try:
            game_dt = datetime.fromisoformat(start_raw.replace('Z', '+00:00'))
        except (ValueError, AttributeError):
            skipped += 1
            continue

        h_score, a_score = simulate(h_stats, a_stats)
        diff  = h_score - a_score
        wp    = win_prob(diff)

        if wp >= 0.5:
            pick_team, pick_wp = home, wp
        else:
            pick_team, pick_wp = away, 1 - wp

        edge  = pick_wp - 0.5

        # Spread edge vs Vegas (positive = model likes home more than Vegas does)
        # Primary: CFBD /lines (integer game ID). Fallback: ESPN odds by team location.
        vegas_home = lines_map.get(game_id)
        if vegas_home is None and espn_lines:
            h_key = _cfbd_name_to_espn(home_raw)
            a_key = _cfbd_name_to_espn(away_raw)
            vegas_home = espn_lines.get((h_key, a_key))
        spread_edge = round(diff - vegas_home, 1) if vegas_home is not None else None
        if spread_edge is not None:
            abs_se = abs(spread_edge)
            label  = 'Elite' if abs_se >= 7 else ('Strong' if abs_se >= 4 else ('Lean' if abs_se >= 2 else ''))
        else:
            label = confidence_label(edge)

        # Use game_dt (not h_pts) to decide if the game has been played.
        # Some CFBD entries return 0 for future game scores instead of null.
        game_started = game_dt <= now
        actual_home = int(h_pts) if (h_pts is not None and game_started) else None
        actual_away = int(a_pts) if (a_pts is not None and game_started) else None

        entry = {
            'gameId':             game_id,
            'homeTeam':           home,
            'awayTeam':           away,
            'predictedHomeScore': h_score,
            'predictedAwayScore': a_score,
            'pick':               pick_team,
            'winProb':            round(pick_wp, 3),
            'confidence':         label,
            'vegasSpread':        vegas_home,
            'spreadEdge':         spread_edge,
            'gameTime':           start_raw,
            'actualHomeScore':    actual_home,
            'actualAwayScore':    actual_away,
        }
        firestore_data.append(entry)

        # Include all upcoming games so the newsletter can show every matchup
        if not game_started and game_dt <= window_end:
            picks.append(entry)

    upcoming_count = sum(1 for g in firestore_data if g['actualHomeScore'] is None)
    print(f'[NCAAF] {len(firestore_data)} games simulated: {upcoming_count} upcoming, '
          f'{len(firestore_data)-upcoming_count} completed  ({skipped} skipped)')
    if missing_teams:
        print(f'[NCAAF] Teams with no stats ({len(missing_teams)} unique): '
              f'{sorted(missing_teams)}')

    picks.sort(key=lambda p: abs(p.get('spreadEdge') or 0), reverse=True)
    for i, p in enumerate(picks):
        p['rank'] = i + 1

    with open(OUTPUT, 'w', encoding='utf-8') as f:
        json.dump(picks, f, indent=2)
    print(f'[NCAAF] {len(picks)} picks saved -> {OUTPUT}')

    save_to_firestore(firestore_data)


if __name__ == '__main__':
    generate_ncaaf_picks()
