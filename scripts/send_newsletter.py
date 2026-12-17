"""
Send a subscriber newsletter via the Beehiiv API.

Sections:
  1. Yesterday's Record   — W/L per sport with overall pct
  2. Closest Calls        — games where |predicted margin - actual margin| was smallest
  3. Today's Top Picks    — top edges across all active sports
  4. Upset Alerts         — model backing Vegas underdogs

Requires env vars:
  BEEHIIV_API_KEY          — from Beehiiv dashboard → Settings → API
  BEEHIIV_PUBLICATION_ID   — from Beehiiv dashboard → Settings → Publication
  FIREBASE_SERVICE_ACCOUNT — for yesterday's Firestore results

Optional:
  NEWSLETTER_STATUS        — "draft" (default) or "confirmed" to send immediately
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import urllib.request

ET = ZoneInfo('America/New_York')
ASSETS = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'src', 'assets'))

BEEHIIV_API_KEY        = os.environ.get('BEEHIIV_API_KEY', '')
BEEHIIV_PUBLICATION_ID = os.environ.get('BEEHIIV_PUBLICATION_ID', '')
NEWSLETTER_STATUS      = os.environ.get('NEWSLETTER_STATUS', 'draft')
SITE_URL               = 'https://jesimon4-scoreboard.web.app'

# ── Helpers ───────────────────────────────────────────────────────────────────

def et_date(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso.replace('Z', '+00:00')).astimezone(ET).strftime('%Y-%m-%d')
    except Exception:
        return ''

def fmt_time(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso.replace('Z', '+00:00')).astimezone(ET).strftime('%-I:%M %p ET')
    except Exception:
        return ''

def ml_correct(pred_home, pred_away, act_home, act_away) -> bool | None:
    if act_home is None or act_away is None:
        return None
    if act_home == act_away:
        return None
    return (pred_home >= pred_away) == (act_home > act_away)

SPORT_ICONS = {'NFL': '🏈', 'NBA': '🏀', 'NHL': '🏒', 'NCAAM': '🏀', 'NCAAF': '🏈', 'Soccer': '⚽', 'MLB': '⚾'}

# ── Styles ────────────────────────────────────────────────────────────────────

BG        = '#ffffff'
DARK      = '#0f1923'
ACCENT    = '#00b4d8'
GREEN     = '#28a745'
RED       = '#dc3545'
GOLD      = '#d4a017'
SUBTLE    = '#f4f6f8'
TEXT      = '#1a1a2a'
MUTED     = '#6b7280'
BORDER    = '#e5e7eb'

CARD = f'background:{SUBTLE};border-radius:10px;padding:16px 20px;margin-bottom:12px'
TD   = f'padding:10px 12px;border-bottom:1px solid {BORDER};font-size:14px;color:{TEXT}'
TH   = f'padding:10px 12px;text-align:left;font-size:12px;font-weight:700;color:{MUTED};text-transform:uppercase;letter-spacing:.5px;background:{SUBTLE}'

def section_header(icon: str, title: str, subtitle: str = '') -> str:
    sub = f'<span style="font-size:13px;font-weight:400;color:{MUTED};margin-left:8px">{subtitle}</span>' if subtitle else ''
    return f"""
    <h2 style="font-size:18px;font-weight:700;color:{DARK};border-left:4px solid {ACCENT};
               padding-left:12px;margin:28px 0 12px">{icon} {title}{sub}</h2>"""

def pill(text: str, color: str) -> str:
    return f'<span style="display:inline-block;background:{color}20;color:{color};font-size:11px;font-weight:700;padding:2px 8px;border-radius:20px;border:1px solid {color}40">{text}</span>'

# ── Firestore fetch ───────────────────────────────────────────────────────────

def fetch_yesterday_games(yesterday: str) -> list:
    sa_json = os.environ.get('FIREBASE_SERVICE_ACCOUNT')
    if not sa_json:
        print('[Newsletter] No FIREBASE_SERVICE_ACCOUNT — skipping Firestore.')
        return []
    try:
        import firebase_admin
        from firebase_admin import credentials, firestore as fb_firestore
        from google.cloud.firestore_v1.base_query import FieldFilter
        import time as _time

        cred = credentials.Certificate(json.loads(sa_json))
        app  = firebase_admin.initialize_app(cred, name='newsletter')
        db   = fb_firestore.client(app)

        # Also check the day after in UTC to catch late-night ET games
        tomorrow_utc = (datetime.strptime(yesterday, '%Y-%m-%d') + timedelta(days=1)).strftime('%Y-%m-%d')

        # Retry up to 3 times on 429 quota errors
        for attempt in range(1, 4):
            try:
                docs  = db.collection('games').where(
                    filter=FieldFilter('gameDate', 'in', [yesterday, tomorrow_utc])
                ).stream()
                games = []
                for d in docs:
                    data = d.to_dict()
                    if (data.get('actualHomeScore') is not None and
                        data.get('predictedHomeScore') is not None and
                        data.get('predictedAwayScore') is not None and
                        et_date(data.get('gameTime', data.get('gameDate', ''))) == yesterday):
                        games.append(data)
                break
            except Exception as exc:
                if '429' in str(exc) and attempt < 3:
                    wait = 30 * attempt
                    print(f'[Newsletter] Firestore 429 — retrying in {wait}s (attempt {attempt})...')
                    _time.sleep(wait)
                else:
                    raise

        firebase_admin.delete_app(app)
        print(f'[Newsletter] Firestore: {len(games)} completed games for {yesterday}')
        return games
    except Exception as exc:
        print(f'[Newsletter] Firestore error: {exc}')
        return []

# ── Section 1: Yesterday's Record ────────────────────────────────────────────

def build_record_section(games: list, yesterday: str) -> str:
    if not games:
        return ''

    by_sport: dict[str, dict] = {}
    for g in games:
        sport = g.get('sport', 'Other')
        if sport not in by_sport:
            by_sport[sport] = {'w': 0, 'l': 0}
        ok = ml_correct(g.get('predictedHomeScore'), g.get('predictedAwayScore'),
                        g.get('actualHomeScore'),    g.get('actualAwayScore'))
        if ok is True:  by_sport[sport]['w'] += 1
        elif ok is False: by_sport[sport]['l'] += 1

    total_w = sum(v['w'] for v in by_sport.values())
    total_l = sum(v['l'] for v in by_sport.values())
    total   = total_w + total_l
    if total == 0:
        return ''

    overall_pct = round(total_w / total * 100)
    pct_color   = GREEN if overall_pct >= 55 else (RED if overall_pct < 45 else GOLD)

    rows = ''
    for sport, rec in sorted(by_sport.items()):
        dec = rec['w'] + rec['l']
        if dec == 0:
            continue
        pct   = round(rec['w'] / dec * 100)
        icon  = SPORT_ICONS.get(sport, '🏆')
        color = GREEN if pct >= 55 else (RED if pct < 45 else GOLD)
        rows += f"""
        <tr>
          <td style="{TD}">{icon} {sport}</td>
          <td style="{TD};text-align:center;font-weight:600">{rec['w']}-{rec['l']}</td>
          <td style="{TD};text-align:center;font-weight:700;color:{color}">{pct}%</td>
        </tr>"""

    return f"""
    {section_header('📊', "Yesterday's Record", yesterday)}
    <div style="text-align:center;margin-bottom:16px">
      <span style="font-size:28px;font-weight:800;color:{pct_color}">{total_w}-{total_l}</span>
      <span style="font-size:16px;color:{MUTED};margin-left:8px">({overall_pct}%)</span>
    </div>
    <table style="border-collapse:collapse;width:100%;background:{BG};border-radius:8px;overflow:hidden;border:1px solid {BORDER}">
      <thead><tr>
        <th style="{TH}">Sport</th>
        <th style="{TH};text-align:center">W-L</th>
        <th style="{TH};text-align:center">Pct</th>
      </tr></thead>
      <tbody>{rows}</tbody>
    </table>"""

# ── Section 2: Closest Calls ─────────────────────────────────────────────────

def build_closest_calls(games: list) -> str:
    """Games where the predicted margin was closest to the actual margin."""
    candidates = []
    for g in games:
        ph = g.get('predictedHomeScore', 0) or 0
        pa = g.get('predictedAwayScore', 0) or 0
        ah = g.get('actualHomeScore')
        aa = g.get('actualAwayScore')
        if ah is None or aa is None:
            continue
        pred_margin   = ph - pa
        actual_margin = ah - aa
        error         = abs(pred_margin - actual_margin)
        ok            = ml_correct(ph, pa, ah, aa)
        candidates.append((error, g, ph, pa, ah, aa, ok))

    if not candidates:
        return ''

    candidates.sort(key=lambda x: x[0])
    top = candidates[:5]

    rows = ''
    for error, g, ph, pa, ah, aa, ok in top:
        sport    = g.get('sport', '')
        icon     = SPORT_ICONS.get(sport, '🏆')
        away     = g.get('awayTeam', '')
        home     = g.get('homeTeam', '')
        pred_str = f'{pa:.1f}–{ph:.1f}' if isinstance(ph, float) else f'{int(pa)}–{int(ph)}'
        act_str  = f'{int(aa)}–{int(ah)}'
        result   = '✅' if ok else ('❌' if ok is False else '—')
        bg       = f'background:#f0fff4' if ok else (f'background:#fff5f5' if ok is False else '')
        rows += f"""
        <tr style="{bg}">
          <td style="{TD}">{icon} {away} @ {home}</td>
          <td style="{TD};text-align:center;color:{MUTED};font-size:13px">{pred_str}</td>
          <td style="{TD};text-align:center;font-weight:600">{act_str}</td>
          <td style="{TD};text-align:center;font-size:13px;color:{GREEN}">{error:.1f} pts off</td>
          <td style="{TD};text-align:center">{result}</td>
        </tr>"""

    return f"""
    {section_header('🎯', 'Closest Calls', 'Model vs. Reality')}
    <p style="font-size:13px;color:{MUTED};margin:0 0 12px">
      Games where the predicted margin was nearest to the actual result.
    </p>
    <table style="border-collapse:collapse;width:100%;background:{BG};border-radius:8px;overflow:hidden;border:1px solid {BORDER}">
      <thead><tr>
        <th style="{TH}">Matchup</th>
        <th style="{TH};text-align:center">Predicted</th>
        <th style="{TH};text-align:center">Actual</th>
        <th style="{TH};text-align:center">Margin Error</th>
        <th style="{TH}"></th>
      </tr></thead>
      <tbody>{rows}</tbody>
    </table>"""

# ── Section 3: Today's Picks by Sport ────────────────────────────────────────

SPORT_FILES = [
    ('NFL',   'nfl-picks.json'),
    ('NBA',   'nba-picks.json'),
    ('NHL',   'nhl-picks.json'),
    ('NCAAM', 'ncaam-picks.json'),
    ('NCAAF', 'ncaaf-picks.json'),
    ('Soccer','soccer-today.json'),  # handled separately below
]

def fmt_score(val, sport: str) -> str:
    if val is None:
        return '—'
    if sport in ('NHL', 'Soccer'):
        return f'{float(val):.1f}'
    return str(int(round(val)))

def load_picks_by_sport(today_et: str) -> tuple[dict, list]:
    """
    Returns (by_sport, all_picks).
    by_sport: {sport: [up to 5 picks sorted by edge]} for today's unstarted games.
    all_picks: flat list of every today pick (used for upset detection).
    """
    now      = datetime.now(timezone.utc)
    by_sport: dict[str, list] = {}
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
            continue
        with open(path, encoding='utf-8') as f:
            picks = json.load(f)

        today_picks = []
        for p in picks:
            gt = p.get('gameTime', '')
            if not gt:
                continue
            try:
                game_dt = datetime.fromisoformat(gt.replace('Z', '+00:00'))
            except ValueError:
                continue
            if game_dt < now or et_date(gt) != today_et:
                continue
            p['_sport'] = sport
            today_picks.append(p)

        if not today_picks:
            continue

        # Sort by absolute spread edge, then win prob
        today_picks.sort(key=lambda p: (
            -abs(p.get('spreadEdge') or 0),
            -p.get('winProb', 0)
        ))
        all_picks.extend(today_picks)
        by_sport[sport] = today_picks[:5]

    # Soccer — load from soccer-today.json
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
            if edge < 0.05:
                continue
            pick    = g['homeTeam'] if wp >= 0.5 else g['awayTeam']
            pick_wp = wp if wp >= 0.5 else 1 - wp
            g['_sport']  = 'Soccer'
            g['pick']    = pick
            g['winProb'] = pick_wp
            g['_edge']   = edge
            soccer_picks.append(g)
        soccer_picks.sort(key=lambda g: -g['_edge'])
        all_picks.extend(soccer_picks)
        if soccer_picks:
            by_sport['Soccer'] = soccer_picks[:5]

    return by_sport, all_picks


def build_sport_section(sport: str, picks: list) -> str:
    icon  = SPORT_ICONS.get(sport, '🏆')
    rows  = ''

    for p in picks:
        away = p.get('awayTeam', '')
        home = p.get('homeTeam', '')
        pick = p.get('pick', '')
        wp   = round(p.get('winProb', 0) * 100)
        conf = p.get('confidence', '')
        se   = p.get('spreadEdge')
        vs   = p.get('vegasSpread')
        gt   = fmt_time(p.get('gameTime', ''))
        ph   = p.get('predictedHomeScore')
        pa   = p.get('predictedAwayScore')

        pred_str = f'{fmt_score(pa, sport)}–{fmt_score(ph, sport)}' if ph is not None else '—'

        conf_color = GREEN if conf == 'Elite' else (ACCENT if conf == 'Strong' else GOLD)

        if se is not None and vs is not None:
            cover    = home if se >= 0 else away
            dog_line = f'-{vs:.1f}' if vs > 0 else f'+{abs(vs):.1f}'
            bet_line = f'<b>{cover}</b> {dog_line} &nbsp;<span style="color:{MUTED};font-size:12px">· edge {se:+.1f}</span>'
        else:
            bet_line = f'<b>{pick}</b> ML &nbsp;<span style="color:{MUTED};font-size:12px">· {wp}%</span>'

        rows += f"""
        <tr>
          <td style="{TD}">{away} @ {home}<br>
            <span style="font-size:12px;color:{MUTED}">{gt}</span></td>
          <td style="{TD}">{bet_line}</td>
          <td style="{TD};text-align:center;color:{MUTED};font-size:13px">{pred_str}</td>
          <td style="{TD};text-align:center">{pill(conf, conf_color) if conf else f'<span style="color:{MUTED}">{wp}%</span>'}</td>
        </tr>"""

    return f"""
    {section_header(icon, f'{sport} Picks')}
    <table style="border-collapse:collapse;width:100%;background:{BG};border-radius:8px;overflow:hidden;border:1px solid {BORDER}">
      <thead><tr>
        <th style="{TH}">Matchup</th>
        <th style="{TH}">Pick / Edge</th>
        <th style="{TH};text-align:center">Predicted</th>
        <th style="{TH};text-align:center">Confidence</th>
      </tr></thead>
      <tbody>{rows}</tbody>
    </table>"""


def build_all_sport_picks(by_sport: dict) -> str:
    if not by_sport:
        return ''
    # Display order
    order = ['NFL', 'NBA', 'NCAAM', 'NCAAF', 'NHL', 'Soccer']
    parts = []
    for sport in order:
        if sport in by_sport:
            parts.append(build_sport_section(sport, by_sport[sport]))
    # Any remaining sports not in the order list
    for sport, picks in by_sport.items():
        if sport not in order:
            parts.append(build_sport_section(sport, picks))
    return '\n'.join(parts)


# ── Section 4: Upset Alerts ───────────────────────────────────────────────────

def build_upset_alerts(all_picks: list) -> str:
    """
    Games where the model predicts the underdog wins OUTRIGHT (not just covers),
    within a reasonable upset range (2.5–16 pts).
    """
    upsets = []

    for p in all_picks:
        vs = p.get('vegasSpread')
        ph = p.get('predictedHomeScore')
        pa = p.get('predictedAwayScore')
        if vs is None or ph is None or pa is None:
            continue

        dog_spread = abs(vs)
        if dog_spread < 2.5 or dog_spread > 16:
            continue

        home_is_dog    = vs < 0   # vegasSpread convention: positive = home favored
        model_wins_home = ph > pa

        # Upset: model predicts the underdog WINS outright
        is_upset = (model_wins_home and home_is_dog) or (not model_wins_home and not home_is_dog)
        if not is_upset:
            continue

        sport = p.get('_sport', '')
        away  = p.get('awayTeam', '')
        home  = p.get('homeTeam', '')
        pick  = home if model_wins_home else away
        gt    = fmt_time(p.get('gameTime', ''))
        icon  = SPORT_ICONS.get(sport, '🏆')
        pred_str = f'{fmt_score(pa, sport)}–{fmt_score(ph, sport)}'

        upsets.append({
            'dog_spread': dog_spread,
            'pick': pick, 'away': away, 'home': home,
            'icon': icon, 'gt': gt, 'pred_str': pred_str, 'sport': sport,
        })

    if not upsets:
        return ''

    upsets.sort(key=lambda x: -x['dog_spread'])

    rows = ''
    for u in upsets[:5]:
        rows += f"""
        <tr>
          <td style="{TD}">{u['icon']} {u['away']} @ {u['home']}<br>
            <span style="font-size:12px;color:{MUTED}">{u['gt']}</span></td>
          <td style="{TD};font-weight:700;color:{GOLD}">{u['pick']} ML</td>
          <td style="{TD};text-align:center;color:{RED}">+{u['dog_spread']:.1f}</td>
          <td style="{TD};text-align:center;color:{MUTED};font-size:13px">{u['pred_str']}</td>
        </tr>"""

    return f"""
    {section_header('⚡', 'Upset Alerts', 'Model picking underdogs to win outright')}
    <p style="font-size:13px;color:{MUTED};margin:0 0 12px">
      The model predicts these underdogs win the game, not just cover.
    </p>
    <table style="border-collapse:collapse;width:100%;background:{BG};border-radius:8px;overflow:hidden;border:1px solid {BORDER}">
      <thead><tr>
        <th style="{TH}">Matchup</th>
        <th style="{TH}">Model Pick</th>
        <th style="{TH};text-align:center">Vegas Line</th>
        <th style="{TH};text-align:center">Predicted Score</th>
      </tr></thead>
      <tbody>{rows}</tbody>
    </table>"""

# ── Assemble & send ───────────────────────────────────────────────────────────

def build_html(record_html: str, closest_html: str, sport_picks_html: str, upset_html: str,
               date_hdr: str, today_et: str) -> str:
    sections = [s for s in [record_html, closest_html, upset_html, sport_picks_html] if s]
    body = '\n'.join(sections)

    return f"""<!DOCTYPE html>
<html>
<head><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f0f2f5;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif">
  <div style="max-width:620px;margin:0 auto;background:{BG}">

    <!-- Header -->
    <div style="background:linear-gradient(135deg,#0f2027,#203a43,#2c5364);padding:28px 24px;text-align:center">
      <div style="font-size:22px;font-weight:800;color:#ffffff;letter-spacing:.5px">🏆 Jack's Models</div>
      <div style="font-size:13px;color:rgba(255,255,255,.65);margin-top:4px">{date_hdr}</div>
      <div style="margin-top:16px">
        <a href="{SITE_URL}" style="display:inline-block;background:#00b4d8;color:white;font-size:13px;
           font-weight:700;padding:9px 22px;border-radius:20px;text-decoration:none">
          Run a Prediction →
        </a>
      </div>
    </div>

    <!-- Content -->
    <div style="padding:20px 24px 32px">
      {body}
    </div>

    <!-- Footer -->
    <div style="background:#f8f9fa;border-top:1px solid {BORDER};padding:20px 24px;text-align:center">
      <p style="font-size:12px;color:{MUTED};margin:0">
        For entertainment only — not financial or betting advice. Must be 21+.
      </p>
      <p style="font-size:12px;color:{MUTED};margin:6px 0 0">
        <a href="{SITE_URL}" style="color:{ACCENT};text-decoration:none">jesimon4-scoreboard.web.app</a>
      </p>
    </div>

  </div>
</body>
</html>"""


def post_to_beehiiv(subject: str, html: str, preview: str) -> None:
    if not BEEHIIV_API_KEY or not BEEHIIV_PUBLICATION_ID:
        print('[Newsletter] BEEHIIV_API_KEY or BEEHIIV_PUBLICATION_ID not set — skipping.')
        return

    url     = f'https://api.beehiiv.com/v2/publications/{BEEHIIV_PUBLICATION_ID}/posts'
    # BASE_ validation error means 'params' = the entire request body (Rails convention).
    # body_content is a top-level field, not nested under content.free.
    payload = json.dumps({
        'title':        subject,
        'subject_line': subject,
        'preview_text': preview,
        'body_content': html,
        'status':       NEWSLETTER_STATUS,
    }).encode('utf-8')

    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            'Authorization':  f'Bearer {BEEHIIV_API_KEY}',
            'Content-Type':   'application/json',
            'Accept':         'application/json',
        },
        method='POST'
    )

    try:
        with urllib.request.urlopen(req) as resp:
            body = json.loads(resp.read())
            post_id = body.get('data', {}).get('id', '—')
            print(f'[Newsletter] Posted to Beehiiv — id={post_id} status={NEWSLETTER_STATUS}')
    except urllib.error.HTTPError as e:
        print(f'[Newsletter] Beehiiv API error {e.code}: {e.read().decode()}')
        raise


def main():
    now       = datetime.now(timezone.utc)
    now_et    = now.astimezone(ET)
    today_et  = now_et.strftime('%Y-%m-%d')
    yest_et   = (now_et - timedelta(days=1)).strftime('%Y-%m-%d')
    date_hdr  = now_et.strftime('%A, %B %d, %Y').replace(' 0', ' ')

    import time; time.sleep(90)  # let Firestore quota recover after other scripts
    yest_games       = fetch_yesterday_games(yest_et)
    record_html      = build_record_section(yest_games, yest_et)
    closest_html     = build_closest_calls(yest_games)

    by_sport, all_picks = load_picks_by_sport(today_et)
    sport_picks_html    = build_all_sport_picks(by_sport)
    upset_html          = build_upset_alerts(all_picks)

    html = build_html(record_html, closest_html, sport_picks_html, upset_html, date_hdr, today_et)

    # Write a local preview file for inspection
    preview_path = os.path.join(os.path.dirname(__file__), 'newsletter_preview.html')
    with open(preview_path, 'w', encoding='utf-8') as f:
        f.write(html)
    print(f'[Newsletter] Preview written -> {preview_path}')

    picks_count = sum(len(v) for v in by_sport.values())
    subject     = f"🏆 Jack's Models — {now_et.strftime('%b %d').replace(' 0', ' ')} | Today's Top Picks + Yesterday's Results"
    preview     = f"{picks_count} picks today · See yesterday's closest calls"

    post_to_beehiiv(subject, html, preview)


if __name__ == '__main__':
    main()
