"""
Send a subscriber newsletter via the Beehiiv API.

Sections:
  1. Yesterday  — ML record + ATS record + 3 closest calls
  2. Pick of the Day  — single best edge across all sports
  3. Upset Alerts  — model backing Vegas dogs to win outright
  4. Per-sport cards  — top 3 picks each sport; sports with no games skipped

Env vars required:
  BEEHIIV_API_KEY          — Beehiiv Settings → API
  BEEHIIV_PUBLICATION_ID   — Beehiiv Settings → Publication
  FIREBASE_SERVICE_ACCOUNT — for yesterday's results + ATS history

Optional:
  NEWSLETTER_STATUS        — "draft" (default) or "confirmed" to send immediately
  EMAIL_USER / EMAIL_PASS  — Gmail credentials for --test mode

CLI flags:
  --test        Send a test preview email to jack.e.simon@gmail.com (no Beehiiv)
  --unit-test   Run pick-label unit tests and exit
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo('America/New_York')
ASSETS = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'src', 'assets'))

BEEHIIV_API_KEY        = os.environ.get('BEEHIIV_API_KEY', '')
BEEHIIV_PUBLICATION_ID = os.environ.get('BEEHIIV_PUBLICATION_ID', '')
NEWSLETTER_STATUS      = os.environ.get('NEWSLETTER_STATUS', 'draft')
FORCE_RESEND           = os.environ.get('FORCE_RESEND', '')
SITE_URL               = 'https://jacksmodels.com'

DATA_HEALTH_PATH = os.path.join(ASSETS, 'data-health.json')

# Maps sport name in by_sport → primary data-freshness key
SPORT_FRESHNESS_KEYS = {
    'NFL':   'nfl_stats',
    'NBA':   'nba_stats',
    'NHL':   'nhl_stats',
    'NCAAM': 'ncaam_stats',
    'NCAAF': 'ncaaf_stats',
    'Soccer':'soccer_stats',
}

# ── Colors ────────────────────────────────────────────────────────────────────

BG     = '#ffffff'
PURPLE = '#7c3aed'
GREEN  = '#16a34a'
RED    = '#dc2626'
GOLD   = '#d97706'
TEXT   = '#111827'
MUTED  = '#6b7280'
BORDER = '#e5e7eb'
SUBTLE = '#f9fafb'

SPORT_ICONS = {
    'NFL': '🏈', 'NBA': '🏀', 'NHL': '🏒',
    'NCAAM': '🏀', 'NCAAF': '🏈', 'Soccer': '⚽', 'MLB': '⚾',
}

# ── Helpers ───────────────────────────────────────────────────────────────────

def et_date(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso.replace('Z', '+00:00')).astimezone(ET).strftime('%Y-%m-%d')
    except Exception:
        return ''

def fmt_time(iso: str) -> str:
    try:
        dt = datetime.fromisoformat(iso.replace('Z', '+00:00')).astimezone(ET)
        h  = dt.strftime('%I').lstrip('0') or '12'
        return f"{h}:{dt.strftime('%M %p ET')}"
    except Exception:
        return ''

def ml_correct(pred_home, pred_away, act_home, act_away):
    if act_home is None or act_away is None:
        return None
    if act_home == act_away:
        return None
    return (pred_home >= pred_away) == (act_home > act_away)

def ats_win(spread_edge, vegas_spread, actual_home_margin):
    """
    Returns True (pick covered), False (miss), None (push or no data).
    spread_edge >= 0 means model backs home; < 0 means model backs away.
    vegas_spread > 0 means home is favored by that many points.
    """
    if spread_edge is None or vegas_spread is None or actual_home_margin is None:
        return None
    if actual_home_margin == vegas_spread:
        return None  # push
    model_backs_home = spread_edge >= 0
    if model_backs_home:
        return actual_home_margin > vegas_spread
    else:
        return actual_home_margin < vegas_spread

def edge_bucket(edge_abs: float) -> str:
    if edge_abs < 3:
        return 'lt3'
    elif edge_abs <= 6:
        return '3to6'
    return 'gt6'

def bucket_label(bucket: str) -> str:
    return {'lt3': '<3 pts', '3to6': '3–6 pts', 'gt6': '6+ pts'}[bucket]

def fmt_score(val, sport: str) -> str:
    if val is None:
        return '—'
    if sport in ('NHL', 'Soccer'):
        return f'{float(val):.1f}'
    return str(int(round(val)))

def format_cover_pick(home: str, away: str, se, vs):
    """
    Returns (cover_team, cover_line, edge_str).
    cover_line shows the spread from the cover team's perspective.
    edge_str is always a positive value like '+4.5'.
    Returns (None, None, None) when spread data is missing.
    """
    if se is None or vs is None:
        return None, None, None
    cover = home if se >= 0 else away
    if cover == home:
        cover_line = f'-{vs:.1f}' if vs > 0 else f'+{abs(vs):.1f}'
    else:
        cover_line = f'+{vs:.1f}' if vs > 0 else f'-{abs(vs):.1f}'
    return cover, cover_line, f'+{abs(se):.1f}'

# ── Unit tests ────────────────────────────────────────────────────────────────

def run_unit_tests() -> bool:
    cases = [
        # (home, away, se, vs, expected_cover, expected_line, description)
        ('Home', 'Georgia St.', -4.5, 20.5, 'Georgia St.', '+20.5', 'Georgia St -20.5 -> +20.5 edge +4.5'),
        ('Home', 'Iona',        -3.5, 21.5, 'Iona',        '+21.5', 'Iona -21.5 -> +21.5 edge +3.5'),
        ('Home', 'New Haven',   -3.5, 15.5, 'New Haven',   '+15.5', 'New Haven -15.5 -> +15.5 edge +3.5'),
        ('Home', 'Phoenix Suns',-4.5,  6.5, 'Phoenix Suns','+6.5',  'Suns +6.5 (away dog) edge +4.5'),
    ]
    all_pass = True
    for home, away, se, vs, exp_cover, exp_line, desc in cases:
        cover, line, edge = format_cover_pick(home, away, se, vs)
        ok = (cover == exp_cover) and (line == exp_line)
        status = 'PASS' if ok else f'FAIL  got cover={cover!r} line={line!r}'
        print(f'  {status}  {desc}')
        if not ok:
            all_pass = False
    return all_pass

# ── Newsletter gate + idempotency ────────────────────────────────────────────

def _load_data_health() -> dict:
    try:
        with open(DATA_HEALTH_PATH, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def eval_gate(by_sport: dict, picks_count: int) -> list[str]:
    """Return a list of reasons to force DRAFT; empty list means OK to publish."""
    health  = _load_data_health()
    reasons: list[str] = []

    if health.get('degraded'):
        for r in health.get('reasons', []):
            reasons.append(r)

    # Sport with games today has stale freshness data
    entries = health.get('entries', {})
    for sport in by_sport:
        key = SPORT_FRESHNESS_KEYS.get(sport)
        if key and entries.get(key, {}).get('stale'):
            reasons.append(f'{sport} has games today but {key} data is stale')

    if picks_count == 0:
        reasons.append('picks_count=0: no upcoming games found for today')

    return reasons


def _send_gate_warning(reasons: list[str], date_str: str) -> None:
    """Email the operator when the gate forces a newsletter to draft."""
    user = os.environ.get('GMAIL_USER', '')
    pw   = os.environ.get('GMAIL_APP_PASSWORD', '')
    to   = os.environ.get('EMAIL_TO', 'jack.e.simon@gmail.com')
    if not user or not pw:
        print('[Newsletter] Gate warning: GMAIL_USER/GMAIL_APP_PASSWORD not set — skipping email.')
        return
    import smtplib
    from email.mime.text import MIMEText
    body = (f"Newsletter for {date_str} was posted as DRAFT because:\n\n"
            + '\n'.join(f'  • {r}' for r in reasons)
            + '\n\nSet FORCE_RESEND=1 to override idempotency; fix the underlying data issue to publish.')
    msg            = MIMEText(body)
    msg['Subject'] = f"[Jack's Models] Newsletter downgraded to draft — {date_str}"
    msg['From']    = user
    msg['To']      = to
    try:
        with smtplib.SMTP_SSL('smtp.gmail.com', 465) as server:
            server.login(user, pw)
            server.sendmail(user, [to], msg.as_string())
        print(f'[Newsletter] Gate warning email sent → {to}')
    except Exception as exc:
        print(f'[Newsletter] Gate warning email failed: {exc}')


def _already_sent(db, date_str: str) -> bool:
    """Return True if Firestore newsletters/{date} already exists and FORCE_RESEND is not set."""
    if FORCE_RESEND:
        print('[Newsletter] FORCE_RESEND set — skipping idempotency check.')
        return False
    if db is None:
        return False
    try:
        doc = db.collection('newsletters').document(date_str).get()
        if doc.exists:
            d = doc.to_dict() or {}
            print(f'[Newsletter] Already sent {date_str} '
                  f'(post_id={d.get("postId","?")}, status={d.get("status","?")}). '
                  f'Set FORCE_RESEND=1 to override.')
            return True
    except Exception as exc:
        print(f'[Newsletter] Idempotency check error: {exc}')
    return False


def _record_sent(db, date_str: str, post_id: str, status: str, subject: str) -> None:
    """Write newsletters/{date} to Firestore as a publish snapshot."""
    if db is None:
        return
    try:
        from firebase_admin import firestore as fb_firestore
        db.collection('newsletters').document(date_str).set({
            'postId':  post_id,
            'status':  status,
            'subject': subject,
            'sentAt':  fb_firestore.SERVER_TIMESTAMP,
        })
        print(f'[Newsletter] Publish snapshot saved: newsletters/{date_str}')
    except Exception as exc:
        print(f'[Newsletter] Error saving publish snapshot: {exc}')


# ── Firestore ─────────────────────────────────────────────────────────────────

def init_firestore():
    sa_json = os.environ.get('FIREBASE_SERVICE_ACCOUNT')
    if not sa_json:
        print('[Newsletter] No FIREBASE_SERVICE_ACCOUNT — Firestore unavailable.')
        return None, None
    try:
        import firebase_admin
        from firebase_admin import credentials, firestore as fb_firestore
        cred = credentials.Certificate(json.loads(sa_json))
        app  = firebase_admin.initialize_app(cred, name='newsletter')
        db   = fb_firestore.client(app)
        return db, app
    except Exception as exc:
        print(f'[Newsletter] Firebase init error: {exc}')
        return None, None

def _stream_with_retry(query, label: str):
    import time as _time
    for attempt in range(1, 4):
        try:
            return list(query.stream())
        except Exception as exc:
            if '429' in str(exc) and attempt < 3:
                wait = 30 * attempt
                print(f'[Newsletter] Firestore 429 on {label} — retry in {wait}s…')
                _time.sleep(wait)
            else:
                raise
    return []

def fetch_yesterday_games(db, yesterday: str) -> list:
    if db is None:
        return []
    try:
        from google.cloud.firestore_v1.base_query import FieldFilter
        tomorrow_utc = (
            datetime.strptime(yesterday, '%Y-%m-%d') + timedelta(days=1)
        ).strftime('%Y-%m-%d')
        docs  = _stream_with_retry(
            db.collection('games').where(
                filter=FieldFilter('gameDate', 'in', [yesterday, tomorrow_utc])
            ),
            'yesterday_games',
        )
        games = [
            d.to_dict() for d in docs
            if d.to_dict().get('actualHomeScore') is not None
            and d.to_dict().get('predictedHomeScore') is not None
            and et_date(d.to_dict().get('gameTime', d.to_dict().get('gameDate', ''))) == yesterday
        ]
        print(f'[Newsletter] Yesterday ({yesterday}): {len(games)} completed games')
        return games
    except Exception as exc:
        print(f'[Newsletter] fetch_yesterday_games error: {exc}')
        return []

def fetch_ats_history(db) -> dict:
    """
    Returns {sport: {bucket: [wins, losses]}} from all graded games that have
    both spreadEdge and vegasSpread.  Only call after the main query quota recovers.
    """
    if db is None:
        return {}
    try:
        from google.cloud.firestore_v1.base_query import FieldFilter
        # >= 0 filter excludes null values in Firestore
        docs = _stream_with_retry(
            db.collection('games').where(filter=FieldFilter('actualHomeScore', '>=', 0)),
            'ats_history',
        )
        raw: dict = {}
        counted = 0
        for d in docs:
            g     = d.to_dict()
            se    = g.get('spreadEdge')
            vs    = g.get('vegasSpread')
            ah    = g.get('actualHomeScore')
            aa    = g.get('actualAwayScore')
            sport = g.get('sport')
            if se is None or vs is None or ah is None or aa is None or not sport:
                continue
            result = ats_win(se, vs, ah - aa)
            if result is None:
                continue
            bucket = edge_bucket(abs(se))
            raw.setdefault(sport, {}).setdefault(bucket, [0, 0])
            raw[sport][bucket][0 if result else 1] += 1
            counted += 1
        print(f'[Newsletter] ATS history: {counted} graded games across {len(raw)} sports')
        return raw
    except Exception as exc:
        print(f'[Newsletter] fetch_ats_history error: {exc}')
        return {}

# ── Yesterday Section ─────────────────────────────────────────────────────────

def build_yesterday_section(games: list, yesterday: str) -> str:
    if not games:
        return ''

    ml_w = ml_l = ats_w = ats_l = 0
    by_sport: dict = {}
    closest: list  = []

    for g in games:
        sport = g.get('sport', 'Other')
        ph    = g.get('predictedHomeScore', 0) or 0
        pa    = g.get('predictedAwayScore', 0) or 0
        ah    = g.get('actualHomeScore')
        aa    = g.get('actualAwayScore')
        se    = g.get('spreadEdge')
        vs    = g.get('vegasSpread')

        by_sport.setdefault(sport, {'ml_w': 0, 'ml_l': 0, 'ats_w': 0, 'ats_l': 0})

        ok = ml_correct(ph, pa, ah, aa)
        if ok is True:
            ml_w += 1
            by_sport[sport]['ml_w'] += 1
        elif ok is False:
            ml_l += 1
            by_sport[sport]['ml_l'] += 1

        if ah is not None and aa is not None:
            ats = ats_win(se, vs, ah - aa)
            if ats is True:
                ats_w += 1
                by_sport[sport]['ats_w'] += 1
            elif ats is False:
                ats_l += 1
                by_sport[sport]['ats_l'] += 1
            raw_err = abs(ph - ah) + abs(pa - aa)
            closest.append((raw_err / max(ah + aa, 1), g, ph, pa, ah, aa, ok))

    ml_total = ml_w + ml_l
    if ml_total == 0:
        return ''

    ml_pct   = round(ml_w / ml_total * 100)
    ml_color = GREEN if ml_pct >= 55 else (RED if ml_pct < 45 else GOLD)

    ats_str = ''
    if ats_w + ats_l > 0:
        ats_pct   = round(ats_w / (ats_w + ats_l) * 100)
        ats_color = GREEN if ats_pct >= 55 else (RED if ats_pct < 45 else GOLD)
        ats_str   = (f'&nbsp;&nbsp;|&nbsp;&nbsp;'
                     f'<b style="color:{ats_color}">{ats_w}-{ats_l}</b>'
                     f'&nbsp;<span style="font-size:14px;color:{MUTED}">ATS ({ats_pct}%)</span>')

    sport_rows = ''
    for sport, rec in sorted(by_sport.items()):
        ml_dec = rec['ml_w'] + rec['ml_l']
        if ml_dec == 0:
            continue
        icon  = SPORT_ICONS.get(sport, '🏆')
        ml_p  = round(rec['ml_w'] / ml_dec * 100)
        ml_c  = GREEN if ml_p >= 55 else (RED if ml_p < 45 else GOLD)
        ats_dec  = rec['ats_w'] + rec['ats_l']
        ats_cell = f"{rec['ats_w']}-{rec['ats_l']}" if ats_dec > 0 else '—'
        sport_rows += (
            f'<tr>'
            f'<td style="padding:8px 12px;border-bottom:1px solid {BORDER};font-size:14px">{icon} {sport}</td>'
            f'<td style="padding:8px 12px;border-bottom:1px solid {BORDER};text-align:center;'
            f'    font-weight:600;font-size:14px;color:{ml_c}">{rec["ml_w"]}-{rec["ml_l"]}</td>'
            f'<td style="padding:8px 12px;border-bottom:1px solid {BORDER};text-align:center;'
            f'    font-size:14px;color:{MUTED}">{ats_cell}</td>'
            f'</tr>'
        )

    closest.sort(key=lambda x: x[0])
    calls_rows = ''
    for error, g, ph, pa, ah, aa, ok in closest[:3]:
        away    = g.get('awayTeam', '')
        home    = g.get('homeTeam', '')
        sport   = g.get('sport', '')
        icon    = SPORT_ICONS.get(sport, '🏆')
        p_str   = f'{int(round(pa))}–{int(round(ph))}'
        a_str   = f'{int(aa)}–{int(ah)}'
        result  = '✅' if ok else ('❌' if ok is False else '—')
        calls_rows += (
            f'<tr>'
            f'<td style="padding:8px 12px;border-bottom:1px solid {BORDER};font-size:13px">{icon} {away} @ {home}</td>'
            f'<td style="padding:8px 12px;border-bottom:1px solid {BORDER};text-align:center;'
            f'    font-size:13px;color:{MUTED}">{p_str}</td>'
            f'<td style="padding:8px 12px;border-bottom:1px solid {BORDER};text-align:center;'
            f'    font-weight:600;font-size:13px">{a_str}</td>'
            f'<td style="padding:8px 12px;border-bottom:1px solid {BORDER};text-align:center;'
            f'    font-size:12px;color:{MUTED}">{error*100:.1f}% off</td>'
            f'<td style="padding:8px 12px;border-bottom:1px solid {BORDER};text-align:center">{result}</td>'
            f'</tr>'
        )

    th = (f'padding:8px 12px;text-align:left;font-size:11px;font-weight:700;'
          f'color:{MUTED};text-transform:uppercase;background:{SUBTLE}')
    th_c = th.replace('text-align:left', 'text-align:center')

    calls_section = ''
    if calls_rows:
        calls_section = f"""
      <h3 style="font-size:14px;font-weight:700;color:{TEXT};margin:16px 0 8px">🎯 Closest Calls</h3>
      <table width="100%" cellpadding="0" cellspacing="0"
             style="border-collapse:collapse;border:1px solid {BORDER};border-radius:8px;overflow:hidden">
        <thead><tr>
          <th style="{th}">Game</th>
          <th style="{th_c}">Predicted</th>
          <th style="{th_c}">Actual</th>
          <th style="{th_c}">Error</th>
          <th style="{th_c}"></th>
        </tr></thead>
        <tbody>{calls_rows}</tbody>
      </table>"""

    return f"""
    <div style="margin:24px 0">
      <h2 style="font-size:17px;font-weight:700;color:{TEXT};border-left:4px solid {PURPLE};
                 padding-left:12px;margin:0 0 12px">📊 Yesterday — {yesterday}</h2>
      <div style="text-align:center;padding:16px 20px;background:{SUBTLE};border-radius:8px;margin-bottom:12px">
        <span style="font-size:28px;font-weight:800;color:{ml_color}">{ml_w}-{ml_l}</span>
        <span style="font-size:14px;color:{MUTED};margin-left:6px">ML ({ml_pct}%)</span>
        {ats_str}
      </div>
      <table width="100%" cellpadding="0" cellspacing="0"
             style="border-collapse:collapse;border:1px solid {BORDER};border-radius:8px;overflow:hidden">
        <thead><tr>
          <th style="{th}">Sport</th>
          <th style="{th_c}">ML</th>
          <th style="{th_c}">ATS</th>
        </tr></thead>
        <tbody>{sport_rows}</tbody>
      </table>
      {calls_section}
    </div>"""

# ── Load today's picks ────────────────────────────────────────────────────────

def load_picks_by_sport(today_et: str) -> tuple:
    """
    Returns (by_sport, all_picks).
    by_sport: {sport: list of today's upcoming games, sorted by |spreadEdge|}
    all_picks: flat list across all sports
    """
    now        = datetime.now(timezone.utc)
    by_sport:  dict = {}
    all_picks: list = []

    files = [
        ('NFL',   'nfl-picks.json'),
        ('NBA',   'nba-picks.json'),
        ('NHL',   'nhl-picks.json'),
        ('NCAAM', 'ncaam-picks.json'),
        ('NCAAF', 'ncaaf-picks.json'),
    ]

    for sport, fname in files:
        path = os.path.join(ASSETS, fname)
        if not os.path.exists(path):
            print(f'[Newsletter] {sport}: file missing ({fname})')
            continue

        with open(path, encoding='utf-8') as f:
            raw = json.load(f)

        total = len(raw)
        past = wrong_date = no_time = 0
        today_picks = []

        for p in raw:
            gt = p.get('gameTime', '')
            if not gt:
                no_time += 1
                continue
            try:
                game_dt = datetime.fromisoformat(gt.replace('Z', '+00:00'))
            except ValueError:
                no_time += 1
                continue
            if game_dt <= now:
                past += 1
                continue
            if et_date(gt) != today_et:
                wrong_date += 1
                continue
            p['_sport'] = sport
            today_picks.append(p)

        print(f'[Newsletter] {sport}: {total} in file -> {len(today_picks)} today '
              f'({past} started/past, {wrong_date} wrong date, {no_time} no gametime)')

        if not today_picks:
            continue

        today_picks.sort(key=lambda p: (
            -abs(p.get('spreadEdge') or 0),
            -p.get('winProb', 0),
        ))
        all_picks.extend(today_picks)
        by_sport[sport] = today_picks

    # Soccer — separate file format
    soccer_path = os.path.join(ASSETS, 'soccer-today.json')
    if os.path.exists(soccer_path):
        with open(soccer_path, encoding='utf-8') as f:
            soccer_data = json.load(f)
        upcoming = [g for g in soccer_data.get('upcoming', [])
                    if g.get('gameDate') == today_et]
        soccer_picks = []
        for g in upcoming:
            wp   = g.get('homeWinProb', 0.5)
            edge = abs(wp - 0.5)
            if edge < 0.03:
                continue
            g['_sport']  = 'Soccer'
            g['pick']    = g['homeTeam'] if wp >= 0.5 else g['awayTeam']
            g['winProb'] = wp if wp >= 0.5 else 1 - wp
            g['_edge']   = edge
            soccer_picks.append(g)
        soccer_picks.sort(key=lambda g: -g['_edge'])
        all_picks.extend(soccer_picks)
        if soccer_picks:
            by_sport['Soccer'] = soccer_picks
        print(f'[Newsletter] Soccer: {len(soccer_picks)} upcoming')

    total_picks = sum(len(v) for v in by_sport.values())
    print(f'[Newsletter] Total: {len(by_sport)} sports, {total_picks} picks loaded')
    return by_sport, all_picks

# ── Pick of the Day ───────────────────────────────────────────────────────────

def build_pick_of_day(all_picks: list) -> str:
    if not all_picks:
        return ''

    best = max(
        all_picks,
        key=lambda p: abs(p.get('spreadEdge') or p.get('_edge', 0) or 0),
    )

    sport    = best.get('_sport', '')
    away     = best.get('awayTeam', '')
    home     = best.get('homeTeam', '')
    icon     = SPORT_ICONS.get(sport, '🏆')
    gt       = fmt_time(best.get('gameTime', ''))
    se       = best.get('spreadEdge')
    vs       = best.get('vegasSpread')
    ph       = best.get('predictedHomeScore')
    pa       = best.get('predictedAwayScore')

    cover, cover_line, edge_str = format_cover_pick(home, away, se, vs)
    if cover is not None:
        pick_html = (f'<b style="font-size:18px">{cover} {cover_line}</b>'
                     f'&nbsp;&nbsp;<span style="font-size:14px;color:{PURPLE}">edge {edge_str}</span>')
        pred_note = ''
        if ph is not None and pa is not None:
            pred_note = (f'<div style="font-size:13px;color:{MUTED};margin-top:6px">'
                         f'Predicted: {fmt_score(pa, sport)}–{fmt_score(ph, sport)}</div>')
    else:
        pick = best.get('pick', home)
        wp   = round(best.get('winProb', 0.5) * 100)
        pick_html = (f'<b style="font-size:18px">{pick} ML</b>'
                     f'&nbsp;&nbsp;<span style="font-size:14px;color:{MUTED}">{wp}% win prob</span>')
        pred_note = ''

    return f"""
    <div style="margin:24px 0">
      <h2 style="font-size:17px;font-weight:700;color:{TEXT};border-left:4px solid {GOLD};
                 padding-left:12px;margin:0 0 10px">🏆 Pick of the Day</h2>
      <table width="100%" cellpadding="0" cellspacing="0">
        <tr>
          <td style="padding:16px 18px;background:{SUBTLE};border:2px solid {GOLD};
                     border-radius:10px">
            <div style="font-size:12px;color:{MUTED};margin-bottom:4px">{icon} {sport} · {away} @ {home} · {gt}</div>
            <div>{pick_html}</div>
            {pred_note}
          </td>
        </tr>
      </table>
    </div>"""

# ── Upset Alerts ──────────────────────────────────────────────────────────────

def _load_nhl_odds() -> dict:
    """Return {team_name: ml_int} for teams with positive (underdog) moneylines."""
    odds_path = os.path.join(ASSETS, 'NHL-Odds.csv')
    result = {}
    if not os.path.exists(odds_path):
        return result
    try:
        with open(odds_path, encoding='utf-8') as f:
            for line in f:
                parts = line.strip().split(',')
                if len(parts) < 2:
                    continue
                team = parts[0].strip()
                ml_str = parts[1].strip().replace('+', '').replace(' ', '')
                try:
                    result[team] = int(ml_str)
                except ValueError:
                    pass
    except Exception:
        pass
    return result


def build_upset_alerts(all_picks: list) -> str:
    nhl_odds = _load_nhl_odds()  # {team_name: ml_int}; positive = underdog

    upsets = []
    for p in all_picks:
        vs    = p.get('vegasSpread')
        ph    = p.get('predictedHomeScore')
        pa    = p.get('predictedAwayScore')
        sport = p.get('_sport', '')

        if ph is None or pa is None:
            continue

        model_wins_home = ph > pa

        if vs is not None:
            # Spread sports (NFL, NBA, NCAAM, NCAAF)
            dog_spread = abs(vs)
            if dog_spread < 2.5 or dog_spread > 16:
                continue
            home_is_dog = vs < 0
            is_upset = (model_wins_home and home_is_dog) or (not model_wins_home and not home_is_dog)
            if not is_upset:
                continue
            pick        = p.get('homeTeam', '') if model_wins_home else p.get('awayTeam', '')
            dog_display = f'+{dog_spread:.1f}'
            dog_sort    = dog_spread

        elif sport == 'NHL' and nhl_odds:
            # NHL: use moneyline odds to identify underdog
            pick = p.get('pick', '')
            if not pick:
                continue
            ml = nhl_odds.get(pick)
            if ml is None or ml <= 110:
                # Not found, is a favorite, or is barely an underdog (<= +110)
                continue
            dog_display = f'+{ml}'
            dog_sort    = ml / 50.0  # scale to roughly match spread units (+200 ≈ 4pts)

        else:
            continue

        away   = p.get('awayTeam', '')
        home   = p.get('homeTeam', '')
        gt     = fmt_time(p.get('gameTime', ''))
        icon   = SPORT_ICONS.get(sport, '🏆')
        pred_s = f'{fmt_score(pa, sport)}–{fmt_score(ph, sport)}'

        # Win probability for the picked (dog) side
        raw_wp = p.get('winProb')
        if raw_wp is not None:
            if p.get('pick') == pick:
                wp_pct = round(raw_wp * 100)
            else:
                wp_pct = round((1 - raw_wp) * 100)
        else:
            wp_pct = None

        upsets.append({
            'dog_sort':    dog_sort,
            'dog_display': dog_display,
            'pick': pick, 'away': away, 'home': home,
            'icon': icon, 'gt': gt, 'pred_str': pred_s,
            'wp_pct': wp_pct,
        })

    if not upsets:
        return ''

    upsets.sort(key=lambda x: -x['dog_sort'])

    th   = (f'padding:8px 12px;text-align:left;font-size:11px;font-weight:700;'
            f'color:{MUTED};text-transform:uppercase;background:{SUBTLE}')
    th_c = th.replace('text-align:left', 'text-align:center')
    td   = f'padding:8px 12px;border-bottom:1px solid {BORDER};font-size:14px'

    rows = ''
    for u in upsets[:5]:
        wp_str = f'{u["wp_pct"]}%' if u['wp_pct'] is not None else '—'
        rows += (
            f'<tr>'
            f'<td style="{td}">{u["icon"]} {u["away"]} @ {u["home"]}'
            f'<br><span style="font-size:12px;color:{MUTED}">{u["gt"]}</span></td>'
            f'<td style="{td};font-weight:700;color:{GOLD}">{u["pick"]} ML</td>'
            f'<td style="{td};text-align:center;font-weight:600;color:{RED}">{u["dog_display"]}</td>'
            f'<td style="{td};text-align:center;color:{MUTED}">{wp_str}</td>'
            f'<td style="{td};text-align:center;font-size:12px;color:{MUTED}">{u["pred_str"]}</td>'
            f'</tr>'
        )

    return f"""
    <div style="margin:24px 0">
      <h2 style="font-size:17px;font-weight:700;color:{TEXT};border-left:4px solid {RED};
                 padding-left:12px;margin:0 0 8px">⚡ Upset Alerts</h2>
      <p style="font-size:13px;color:{MUTED};margin:0 0 10px">
        Model backs these underdogs to win outright.
      </p>
      <table width="100%" cellpadding="0" cellspacing="0"
             style="border-collapse:collapse;border:1px solid {BORDER};border-radius:8px;overflow:hidden">
        <thead><tr>
          <th style="{th}">Game</th>
          <th style="{th}">Pick</th>
          <th style="{th_c}">Dog Line</th>
          <th style="{th_c}">Win Prob</th>
          <th style="{th_c}">Predicted</th>
        </tr></thead>
        <tbody>{rows}</tbody>
      </table>
    </div>"""

# ── Per-sport cards ───────────────────────────────────────────────────────────

def build_sport_section(sport: str, picks: list, ats_history: dict) -> str:
    icon  = SPORT_ICONS.get(sport, '🏆')
    cards = ''

    for p in picks[:3]:  # max 3 per sport
        away = p.get('awayTeam', '')
        home = p.get('homeTeam', '')
        se   = p.get('spreadEdge')
        vs   = p.get('vegasSpread')
        gt   = fmt_time(p.get('gameTime', ''))
        ph   = p.get('predictedHomeScore')
        pa   = p.get('predictedAwayScore')
        wp   = p.get('winProb', 0)

        cover, cover_line, edge_str = format_cover_pick(home, away, se, vs)

        if cover is not None:
            pick_html = (f'<b>{cover} {cover_line}</b>'
                         f'&nbsp;<span style="color:{PURPLE};font-size:12px">· edge {edge_str}</span>')
            ats_note = ''
            if se is not None:
                sport_hist = ats_history.get(sport, {})
                bucket     = edge_bucket(abs(se))
                rec        = sport_hist.get(bucket, [0, 0])
                total      = rec[0] + rec[1]
                if total >= 30:
                    pct   = round(rec[0] / total * 100)
                    color = GREEN if pct >= 55 else (RED if pct < 45 else GOLD)
                    ats_note = (
                        f'<div style="font-size:11px;color:{color};margin-top:3px">'
                        f'{rec[0]}-{rec[1]} ATS ({pct}%) in {bucket_label(bucket)} bucket</div>'
                    )
        else:
            pick_wp   = round(wp * 100)
            pick_name = p.get('pick', '')
            pick_html = (f'<b>{pick_name} ML</b>'
                         f'&nbsp;<span style="color:{MUTED};font-size:12px">· {pick_wp}% win prob</span>')
            ats_note = ''

        pred_note = ''
        if ph is not None and pa is not None:
            pred_note = (
                f'<div style="font-size:12px;color:{MUTED};margin-top:3px">'
                f'Predicted: {fmt_score(pa, sport)}–{fmt_score(ph, sport)}</div>'
            )

        cards += f"""
        <table width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:8px">
          <tr>
            <td style="padding:12px 14px;border:1px solid {BORDER};border-radius:8px">
              <div style="font-size:12px;color:{MUTED};margin-bottom:3px">{away} @ {home} · {gt}</div>
              <div style="font-size:14px;color:{TEXT}">{pick_html}</div>
              {ats_note}
              {pred_note}
            </td>
          </tr>
        </table>"""

    return f"""
    <div style="margin:24px 0">
      <h2 style="font-size:17px;font-weight:700;color:{TEXT};border-left:4px solid {PURPLE};
                 padding-left:12px;margin:0 0 10px">{icon} {sport} Picks</h2>
      {cards}
    </div>"""


def build_all_sport_picks(by_sport: dict, ats_history: dict) -> str:
    if not by_sport:
        return ''
    order = ['NFL', 'NBA', 'NCAAM', 'NCAAF', 'NHL', 'Soccer']
    parts = [build_sport_section(s, by_sport[s], ats_history)
             for s in order if s in by_sport]
    for sport, picks in by_sport.items():
        if sport not in order:
            parts.append(build_sport_section(sport, picks, ats_history))
    return '\n'.join(parts)

# ── HTML assembly ─────────────────────────────────────────────────────────────

def build_html(yesterday_html: str, pick_of_day_html: str, upset_html: str,
               sport_picks_html: str, date_hdr: str) -> str:
    sections = [s for s in [yesterday_html, pick_of_day_html, upset_html, sport_picks_html] if s]
    body     = '\n'.join(sections)

    return f"""<!DOCTYPE html>
<html>
<head><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif">
  <div style="max-width:600px;margin:0 auto;background:{BG}">

    <!-- Header (white background — no dark colors that Beehiiv strips) -->
    <div style="padding:28px 24px 20px;text-align:center;border-bottom:3px solid {PURPLE}">
      <div style="font-size:24px;font-weight:800;color:{TEXT}">🏆 Jack's Models</div>
      <div style="font-size:13px;color:{MUTED};margin-top:4px">{date_hdr}</div>
    </div>

    <!-- Content -->
    <div style="padding:20px 24px 24px">
      {body}

      <!-- CTA Button -->
      <div style="text-align:center;margin:32px 0 8px">
        <a href="{SITE_URL}" style="display:inline-block;background:{PURPLE};color:#ffffff;
           font-size:14px;font-weight:700;padding:12px 28px;border-radius:24px;
           text-decoration:none;letter-spacing:.3px">
          See every edge →
        </a>
      </div>
    </div>

    <!-- Footer -->
    <div style="border-top:1px solid {BORDER};padding:16px 24px;text-align:center">
      <p style="font-size:12px;color:{MUTED};margin:0">
        For entertainment only · 21+ · Not betting advice · No guarantee of results.
      </p>
      <p style="font-size:12px;color:{MUTED};margin:6px 0 0">
        <a href="{SITE_URL}/results" style="color:{PURPLE};text-decoration:none">Past results</a>
        &nbsp;·&nbsp;
        <a href="{SITE_URL}" style="color:{PURPLE};text-decoration:none">jacksmodels.com</a>
      </p>
    </div>

  </div>
</body>
</html>"""

# ── Delivery ──────────────────────────────────────────────────────────────────

def post_to_beehiiv(subject: str, html: str, preview: str, status: str = None) -> str:
    """Post to Beehiiv and return the new post ID, or '' on failure/skip."""
    effective = status or NEWSLETTER_STATUS
    if not BEEHIIV_API_KEY or not BEEHIIV_PUBLICATION_ID:
        print('[Newsletter] BEEHIIV_API_KEY or BEEHIIV_PUBLICATION_ID not set — skipping.')
        return ''
    import urllib.request
    url     = f'https://api.beehiiv.com/v2/publications/{BEEHIIV_PUBLICATION_ID}/posts'
    payload = json.dumps({
        'title':        subject,
        'body_content': html,
        'status':       effective,
        'email_settings': {
            'email_subject_line': subject,
            'email_preview_text': preview,
        },
    }).encode('utf-8')
    req = urllib.request.Request(
        url, data=payload,
        headers={
            'Authorization': f'Bearer {BEEHIIV_API_KEY}',
            'Content-Type':  'application/json',
            'Accept':        'application/json',
        },
        method='POST',
    )
    try:
        import urllib.error
        with urllib.request.urlopen(req) as resp:
            data    = json.loads(resp.read())
            post_id = data.get('data', {}).get('id', '')
            print(f'[Newsletter] Beehiiv post id={post_id} status={effective}')
            return post_id
    except urllib.error.HTTPError as exc:
        print(f'[Newsletter] Beehiiv error {exc.code}: {exc.read().decode()}')
        raise


def send_test_email(to_addr: str, subject: str, html: str) -> None:
    """Send a preview via Gmail SMTP — does not post to Beehiiv."""
    import smtplib
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText

    user = os.environ.get('GMAIL_USER', '')
    pw   = os.environ.get('GMAIL_APP_PASSWORD', '')
    if not user or not pw:
        print('[Newsletter] GMAIL_USER / GMAIL_APP_PASSWORD not set — cannot send test email.')
        return

    msg            = MIMEMultipart('alternative')
    msg['Subject'] = f'[TEST] {subject}'
    msg['From']    = user
    msg['To']      = to_addr
    msg.attach(MIMEText(html, 'html'))

    with smtplib.SMTP_SSL('smtp.gmail.com', 465) as server:
        server.login(user, pw)
        server.sendmail(user, [to_addr], msg.as_string())
    print(f'[Newsletter] Test email sent -> {to_addr}')

# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    test_mode = '--test'      in sys.argv
    unit_test = '--unit-test' in sys.argv

    if unit_test:
        print('Running unit tests for format_cover_pick…')
        ok = run_unit_tests()
        sys.exit(0 if ok else 1)

    now      = datetime.now(timezone.utc)
    now_et   = now.astimezone(ET)
    today_et = now_et.strftime('%Y-%m-%d')
    yest_et  = (now_et - timedelta(days=1)).strftime('%Y-%m-%d')
    date_hdr = now_et.strftime('%A, %B %d, %Y').replace(' 0', ' ')

    if not test_mode:
        import time
        print('[Newsletter] Waiting 90s for Firestore quota to recover…')
        time.sleep(90)

    db, app = init_firestore()

    # ── Idempotency guard ──────────────────────────────────────────────────────
    if not test_mode and _already_sent(db, today_et):
        _cleanup_app(app)
        return

    yest_games  = fetch_yesterday_games(db, yest_et)
    ats_history = fetch_ats_history(db)

    yesterday_html      = build_yesterday_section(yest_games, yest_et)
    by_sport, all_picks = load_picks_by_sport(today_et)
    pick_of_day_html    = build_pick_of_day(all_picks)
    upset_html          = build_upset_alerts(all_picks)
    sport_picks_html    = build_all_sport_picks(by_sport, ats_history)

    html = build_html(yesterday_html, pick_of_day_html, upset_html, sport_picks_html, date_hdr)

    preview_path = os.path.join(os.path.dirname(__file__), 'newsletter_preview.html')
    with open(preview_path, 'w', encoding='utf-8') as f:
        f.write(html)
    print(f'[Newsletter] Preview → {preview_path}')

    picks_count  = sum(len(v) for v in by_sport.values())
    subject      = (f"🏆 Jack's Models — {now_et.strftime('%b %d').replace(' 0', ' ')}"
                    f" | Today's Top Picks")
    preview_text = f"{picks_count} picks today across {len(by_sport)} sports"

    if test_mode:
        send_test_email('jack.e.simon@gmail.com', subject, html)
        _cleanup_app(app)
        return

    # ── Data gate: downgrade confirmed → draft when data is degraded ───────────
    effective_status = NEWSLETTER_STATUS
    reasons = eval_gate(by_sport, picks_count)
    if reasons and NEWSLETTER_STATUS == 'confirmed':
        effective_status = 'draft'
        print(f'[Newsletter] Gate forced DRAFT ({len(reasons)} issue(s)):')
        for r in reasons:
            print(f'  - {r}')
        _send_gate_warning(reasons, today_et)

    # ── Publish ────────────────────────────────────────────────────────────────
    post_id = post_to_beehiiv(subject, html, preview_text, status=effective_status)
    if post_id:
        _record_sent(db, today_et, post_id, effective_status, subject)

    _cleanup_app(app)


def _cleanup_app(app) -> None:
    if app is not None:
        try:
            import firebase_admin
            firebase_admin.delete_app(app)
        except Exception:
            pass


if __name__ == '__main__':
    main()
