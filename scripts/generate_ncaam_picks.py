"""
Generate NCAA Men's Basketball picks and write ncaam-picks.json.
Also saves predictions to Firestore (Results page).

Schedule source: ESPN DI scoreboard (groups=50, no auth required).
Stats source:    NCAAM-Stats.csv (written daily by fetch_ncaam_stats.py).

Simulation mirrors scoreboard.component.ts NCAAM case:
  averageAdjT = homeTeam.adjT * awayTeam.TRank
  homeScore   = floor(((homeTeam.adjO * awayTeam.DRank) / 100) * averageAdjT + HomeAdv/2 + 0.7)
  awayScore   = floor(((awayTeam.adjO * homeTeam.DRank) / 100) * averageAdjT - HomeAdv/2 + 0.7)

Win probability (mirrors scoreboard.component.ts NCAAM):
  winProb = 0.495911 + 0.02832 * abs(scoreDiff)   (capped at 0.99)
"""

import csv
import json
import math
import os
import sys
import time
import requests
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(__file__))
import spread_archive
from game_common import (
    NCAAM_ESPN_TO_CSV,
    ncaam_doc_id,
    batch_get_docs,
)

ASSETS     = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'src', 'assets'))
STATS_PATH = os.path.join(ASSETS, 'NCAAM-Stats.csv')
OUTPUT     = os.path.join(ASSETS, 'ncaam-picks.json')
SA_JSON    = os.environ.get('FIREBASE_SERVICE_ACCOUNT', '')
ET         = ZoneInfo('America/New_York')


def load_stats() -> dict:
    stats = {}
    if not os.path.exists(STATS_PATH):
        print('[NCAAM Picks] NCAAM-Stats.csv not found.')
        return stats
    with open(STATS_PATH, encoding='utf-8') as f:
        for row in csv.DictReader(f):
            try:
                team = row['Team'].strip()
                stats[team] = {
                    'adjO':    float(row['AdjO']),
                    'adjD':    float(row['AdjD']),
                    'adjT':    float(row['AdjT']),
                    'ORank':   float(row['Orank']),
                    'DRank':   float(row['Drank']),
                    'TRank':   float(row['Trank']),
                    'HomeAdv': float(row['HomeAdv']),
                }
            except (ValueError, KeyError):
                continue
    print(f'[NCAAM Picks] Loaded stats for {len(stats)} teams.')
    return stats


def resolve_name(espn_short: str) -> str:
    return NCAAM_ESPN_TO_CSV.get(espn_short, espn_short)


def fetch_schedule(dates: list[str]) -> list:
    games = []
    seen  = set()
    for date_str in dates:
        compact = date_str.replace('-', '')
        url = (f'https://site.api.espn.com/apis/site/v2/sports/basketball'
               f'/mens-college-basketball/scoreboard?dates={compact}&groups=50&limit=300')
        try:
            resp = requests.get(url, timeout=20, headers={'User-Agent': 'Mozilla/5.0'})
            if resp.status_code != 200:
                print(f'[NCAAM Picks] ESPN {date_str}: HTTP {resp.status_code}')
                continue
            for event in resp.json().get('events', []):
                eid = event.get('id')
                if eid not in seen:
                    seen.add(eid)
                    games.append(event)
            time.sleep(0.3)
        except Exception as exc:
            print(f'[NCAAM Picks] ESPN {date_str} error: {exc}')
    print(f'[NCAAM Picks] Fetched {len(games)} total events')
    return games


def parse_event(event: dict) -> dict | None:
    comp        = (event.get('competitions') or [{}])[0]
    competitors = comp.get('competitors', [])
    if len(competitors) < 2:
        return None
    home_comp = next((c for c in competitors if c.get('homeAway') == 'home'), None)
    away_comp = next((c for c in competitors if c.get('homeAway') == 'away'), None)
    if not home_comp or not away_comp:
        return None

    home_espn = (home_comp.get('team') or {}).get('shortDisplayName', '')
    away_espn = (away_comp.get('team') or {}).get('shortDisplayName', '')
    home_name = resolve_name(home_espn)
    away_name = resolve_name(away_espn)

    start_utc = event.get('date', '')
    status    = (comp.get('status') or {}).get('type', {})
    is_final  = status.get('completed', False)
    home_score = away_score = None
    if is_final:
        try:
            home_score = int(home_comp.get('score', 0))
            away_score = int(away_comp.get('score', 0))
        except (TypeError, ValueError):
            pass

    # ESPN provides odds for notable NCAAM games (negative spread = home favorite)
    odds_list    = comp.get('odds') or []
    vegas_spread = None
    if odds_list:
        raw = odds_list[0].get('spread')
        if raw is not None:
            try:
                vegas_spread = round(-float(raw), 1)
            except (ValueError, TypeError):
                pass

    return {
        'gameId':      event.get('id'),
        'homeTeam':    home_name,
        'awayTeam':    away_name,
        'startUTC':    start_utc,
        'isFinal':     is_final,
        'homeActual':  home_score,
        'awayActual':  away_score,
        'vegasSpread': vegas_spread,
    }


def simulate(home: dict, away: dict) -> tuple[int, int]:
    avg_t      = home['adjT'] * away['TRank']
    home_adv   = home['HomeAdv'] / 2
    home_score = math.floor(((home['adjO'] * away['DRank']) / 100) * avg_t + home_adv + 0.7)
    away_score = math.floor(((away['adjO'] * home['DRank']) / 100) * avg_t - home_adv + 0.7)
    return home_score, away_score


def win_prob(score_diff: int) -> float:
    return min(0.99, 0.495911 + 0.02832 * abs(score_diff))


def confidence_label(wp: float) -> str:
    edge = wp - 0.5
    if edge >= 0.18: return 'Elite'
    if edge >= 0.10: return 'Strong'
    if edge >= 0.05: return 'Lean'
    return ''


def save_to_firestore(picks_data: list):
    # ── 1. Always update spread archive (independent of Firestore availability) ─
    archive_entries = {}
    for p in picks_data:
        home     = p['homeTeam']
        away     = p['awayTeam']
        gt       = p.get('gameTime', '')
        date_str = gt[:10] if gt else ''
        doc_id   = ncaam_doc_id(home, away, date_str)
        if p.get('actualHomeScore') is None and p.get('vegasSpread') is not None:
            entry = {'vegasSpread': p['vegasSpread']}
            if p.get('spreadEdge') is not None:
                entry['spreadEdge'] = p['spreadEdge']
            archive_entries[doc_id] = entry
    spread_archive.merge(archive_entries)
    archive_on_disk = spread_archive.load()

    # ── 2. Write predictions to Firestore ──────────────────────────────────────
    if not SA_JSON:
        print('[NCAAM Picks] FIREBASE_SERVICE_ACCOUNT not set -- skipping Firestore.')
        return
    try:
        import firebase_admin
        from firebase_admin import credentials, firestore as fb_firestore
    except ImportError:
        print('[NCAAM Picks] firebase-admin not installed -- skipping Firestore.')
        return
    try:
        cred = credentials.Certificate(json.loads(SA_JSON))
        app  = firebase_admin.initialize_app(cred, name='ncaam_picks')
        db   = fb_firestore.client(app)
        now_utc = datetime.now(timezone.utc)
        created = updated = skipped = 0

        # Phase 1: build (doc_id, doc_ref, pick) tuples
        pairs = []
        for p in picks_data:
            home     = p['homeTeam']
            away     = p['awayTeam']
            gt       = p.get('gameTime', '')
            date_str = gt[:10] if gt else ''
            doc_id   = ncaam_doc_id(home, away, date_str)
            doc_ref  = db.collection('games').document(doc_id)
            pairs.append((doc_id, doc_ref, p))

        # Phase 2: batch-read all existing docs in chunks (avoid 429 quota exhaustion)
        all_refs             = [doc_ref for _, doc_ref, _ in pairs]
        existing, failed_ids = batch_get_docs(db, all_refs, label='NCAAM Picks')

        # Phase 3: process each pick using the pre-fetched snapshot
        for doc_id, doc_ref, p in pairs:
            home        = p['homeTeam']
            away        = p['awayTeam']
            gt          = p.get('gameTime', '')
            date_str    = gt[:10] if gt else ''
            snap        = existing.get(doc_id)
            if doc_id in failed_ids:
                skipped += 1
                continue
            actual_home = p.get('actualHomeScore')
            actual_away = p.get('actualAwayScore')

            prediction_locked = False
            if gt:
                try:
                    game_dt = datetime.fromisoformat(gt.replace('Z', '+00:00'))
                    prediction_locked = (game_dt - now_utc).total_seconds() < 24 * 3600
                except ValueError:
                    pass

            if snap and snap.exists:
                existing_data = snap.to_dict()
                pred_fields = {
                    'predictedHomeScore': p['predictedHomeScore'],
                    'predictedAwayScore': p['predictedAwayScore'],
                    'pick':               p.get('pick', ''),
                    'winProb':            p.get('winProb', 0),
                    'confidence':         p.get('confidence', ''),
                    'vegasSpread':        p.get('vegasSpread'),
                    'spreadEdge':         p.get('spreadEdge'),
                }
                if actual_home is not None and existing_data.get('actualHomeScore') is None:
                    score_update = {'actualHomeScore': actual_home, 'actualAwayScore': actual_away}
                    if existing_data.get('vegasSpread') is None:
                        vs = p.get('vegasSpread')
                        se = p.get('spreadEdge')
                        if vs is None:
                            arch = archive_on_disk.get(doc_id, {})
                            vs   = arch.get('vegasSpread')
                            se   = arch.get('spreadEdge')
                        if vs is not None:
                            score_update['vegasSpread'] = vs
                            if se is not None:
                                score_update['spreadEdge'] = se
                    doc_ref.update(score_update)
                    updated += 1
                elif existing_data.get('actualHomeScore') is None and not prediction_locked:
                    # Pre-game update: refresh predictions but never overwrite a stored spread
                    # with None — ESPN doesn't publish odds for games more than ~1 day out.
                    update = {k: v for k, v in pred_fields.items()
                              if k not in ('vegasSpread', 'spreadEdge')}
                    if p.get('vegasSpread') is not None:
                        update['vegasSpread'] = p['vegasSpread']
                        if p.get('spreadEdge') is not None:
                            update['spreadEdge'] = p['spreadEdge']
                    doc_ref.update(update)
                    updated += 1
                elif existing_data.get('predictedHomeScore') is None:
                    # Completed game missing prediction (results script ran first) — backfill
                    # Recover spread from archive if ESPN has already dropped it post-game.
                    backfill = {k: v for k, v in pred_fields.items()
                                if k not in ('vegasSpread', 'spreadEdge')}
                    if existing_data.get('vegasSpread') is None:
                        vs = p.get('vegasSpread')
                        se = p.get('spreadEdge')
                        if vs is None:
                            arch = archive_on_disk.get(doc_id, {})
                            vs   = arch.get('vegasSpread')
                            se   = arch.get('spreadEdge')
                        if vs is not None:
                            backfill['vegasSpread'] = vs
                            if se is not None:
                                backfill['spreadEdge'] = se
                    backfill['predictionBackfilled'] = True
                    doc_ref.update(backfill)
                    updated += 1
                else:
                    if existing_data.get('actualHomeScore') is None:
                        # Prediction locked — still push latest spread from ESPN or archive.
                        vs = p.get('vegasSpread')
                        se = p.get('spreadEdge')
                        if vs is None:
                            arch = archive_on_disk.get(doc_id, {})
                            vs   = arch.get('vegasSpread')
                            se   = arch.get('spreadEdge')
                        if vs is not None and existing_data.get('vegasSpread') != vs:
                            lock_upd = {'vegasSpread': vs}
                            if se is not None:
                                lock_upd['spreadEdge'] = se
                            doc_ref.update(lock_upd)
                            updated += 1
                        else:
                            skipped += 1
                    elif existing_data.get('vegasSpread') is None:
                        # Completed game missing spread — restore from archive.
                        arch = archive_on_disk.get(doc_id, {})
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
                    'sport':              'NCAAM',
                    'homeTeam':           home,
                    'awayTeam':           away,
                    'predictedHomeScore': p['predictedHomeScore'],
                    'predictedAwayScore': p['predictedAwayScore'],
                    'pick':               p.get('pick', ''),
                    'winProb':            p.get('winProb', 0),
                    'confidence':         p.get('confidence', ''),
                    'gameTime':           gt,
                    'gameDate':           date_str,
                    'timestamp':          fb_firestore.SERVER_TIMESTAMP,
                }
                doc_data['actualHomeScore'] = actual_home
                doc_data['actualAwayScore'] = actual_away
                vs = p.get('vegasSpread')
                se = p.get('spreadEdge')
                if vs is None:
                    arch = archive_on_disk.get(doc_id, {})
                    vs   = arch.get('vegasSpread')
                    se   = arch.get('spreadEdge')
                if vs is not None:
                    doc_data['vegasSpread'] = vs
                    if se is not None:
                        doc_data['spreadEdge'] = se
                doc_ref.set(doc_data, merge=True)
                created += 1

        firebase_admin.delete_app(app)
        print(f'[NCAAM Picks] Firestore: {created} created, {updated} updated, {skipped} skipped.')
    except Exception as exc:
        print(f'[NCAAM Picks] Firestore error: {exc}')


def main():
    stats = load_stats()
    if not stats:
        print('[NCAAM Picks] No stats -- aborting.')
        sys.exit(1)

    now    = datetime.now(timezone.utc)
    now_et = now.astimezone(ET)
    # Past 3 days + today + next 2 days (extra history handles gaps in daily runs)
    et_dates = [(now_et + timedelta(days=d)).strftime('%Y-%m-%d') for d in range(-3, 3)]

    raw_events = fetch_schedule(et_dates)
    picks          = []
    firestore_data = []
    skipped        = 0

    for event in raw_events:
        parsed = parse_event(event)
        if not parsed:
            skipped += 1
            continue

        home_name = parsed['homeTeam']
        away_name = parsed['awayTeam']
        h_stats   = stats.get(home_name)
        a_stats   = stats.get(away_name)
        if not h_stats or not a_stats:
            skipped += 1
            continue

        h_score, a_score = simulate(h_stats, a_stats)
        diff = h_score - a_score
        wp   = win_prob(diff)
        if diff >= 0:
            pick_team, pick_wp = home_name, wp
        else:
            pick_team, pick_wp = away_name, wp

        # Spread edge vs Vegas when ESPN provides a line
        vegas_home  = parsed.get('vegasSpread')
        spread_edge = round(diff - vegas_home, 1) if vegas_home is not None else None
        if spread_edge is not None:
            abs_se = abs(spread_edge)
            label  = 'Elite' if abs_se >= 7 else ('Strong' if abs_se >= 4 else ('Lean' if abs_se >= 2 else ''))
        else:
            label = confidence_label(pick_wp)

        entry = {
            'homeTeam':           home_name,
            'awayTeam':           away_name,
            'predictedHomeScore': h_score,
            'predictedAwayScore': a_score,
            'actualHomeScore':    parsed['homeActual'],
            'actualAwayScore':    parsed['awayActual'],
            'pick':               pick_team,
            'winProb':            round(pick_wp, 3),
            'confidence':         label,
            'vegasSpread':        vegas_home,
            'spreadEdge':         spread_edge,
            'gameTime':           parsed['startUTC'],
        }
        firestore_data.append(entry)

        game_started = parsed['startUTC'] and (
            datetime.fromisoformat(parsed['startUTC'].replace('Z', '+00:00')) <= now
        )
        vs = entry.get('vegasSpread')
        spread_too_large = vs is not None and abs(vs) > 25
        if not game_started and not spread_too_large:
            picks.append(entry)

    picks.sort(key=lambda p: abs(p.get('spreadEdge') or 0), reverse=True)
    for i, p in enumerate(picks):
        p['rank'] = i + 1

    with open(OUTPUT, 'w', encoding='utf-8') as f:
        json.dump(picks, f, indent=2)
    print(f'[NCAAM Picks] Wrote {len(picks)} upcoming picks -> {OUTPUT}  ({skipped} events skipped)')

    save_to_firestore(firestore_data)


if __name__ == '__main__':
    main()
