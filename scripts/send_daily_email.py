"""
Send a daily morning email covering all active sports:
  - Soccer: yesterday's results + today's upcoming picks (soccer-today.json)
  - MLB:    yesterday's top picks vs actual results (top-picks.json + statsapi)
  - NCAAF:  yesterday's results (Firestore) + upcoming picks (ncaaf-picks.json)
  - NFL:    this week's top picks if nfl-picks.json exists and has entries

Runs from the soccer workflow at 12:30 UTC.

Requires:
  GMAIL_USER         — sender Gmail address
  GMAIL_APP_PASSWORD — Gmail app password (Settings > Security > App passwords)
  EMAIL_TO           — recipient; defaults to GMAIL_USER
"""

import base64
import json
import os
import smtplib
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo('America/New_York')
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

ASSETS               = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'src', 'assets'))
TODAY_PATH           = os.path.join(ASSETS, 'soccer-today.json')
PICKS_PATH           = os.path.join(ASSETS, 'top-picks.json')
YESTERDAY_PICKS_PATH = os.path.join(ASSETS, 'top-picks-yesterday.json')
NFL_PATH             = os.path.join(ASSETS, 'nfl-picks.json')
NCAAF_PATH           = os.path.join(ASSETS, 'ncaaf-picks.json')
NHL_PATH             = os.path.join(ASSETS, 'nhl-picks.json')
NBA_PATH             = os.path.join(ASSETS, 'nba-picks.json')
NCAAM_PATH           = os.path.join(ASSETS, 'ncaam-picks.json')

GMAIL_USER  = os.environ.get('GMAIL_USER', '')
GMAIL_PASS  = os.environ.get('GMAIL_APP_PASSWORD', '')
EMAIL_TO    = os.environ.get('EMAIL_TO', GMAIL_USER)

SOCCER_URL  = 'https://jesimon4-scoreboard.web.app/soccer-scoreboard'
MLB_URL     = 'https://jesimon4-scoreboard.web.app/scoreboard'


# ── Helpers ───────────────────────────────────────────────────────────────────

def _et_date(game_time_str: str) -> str:
    """Convert a UTC ISO game time string to its calendar date in Eastern time."""
    try:
        dt = datetime.fromisoformat(game_time_str.replace('Z', '+00:00')).astimezone(ET)
        return dt.strftime('%Y-%m-%d')
    except Exception:
        return ''

def pick_correct_soccer(pred_home, pred_away, act_home, act_away):
    if act_home is None or act_away is None:
        return None
    return ('home' if pred_home > pred_away else 'away') == \
           ('home' if act_home  > act_away  else 'away')


def pick_correct_mlb(pick_team, away_team, home_team, away_score, home_score):
    if away_score is None or home_score is None:
        return None
    actual_winner = home_team if home_score > away_score else away_team
    return pick_team == actual_winner


def summary_color(pct: int) -> str:
    if pct >= 55: return '#28a745'
    if pct < 45:  return '#dc3545'
    return '#856404'


TABLE_HEADER_STYLE = 'background:#1a1a2e;color:white'
TD = 'padding:8px;border-bottom:1px solid #ddd'


# ── Soccer section ────────────────────────────────────────────────────────────

SOCCER_SPORTS = ['Champions League', 'Premier League', 'La Liga', 'Serie A', 'Bundesliga', 'Ligue 1']


def fetch_soccer_from_firestore(yesterday: str) -> list:
    """Return yesterday's soccer game docs from Firestore with original predicted scores."""
    sa_json = os.environ.get('FIREBASE_SERVICE_ACCOUNT')
    if not sa_json:
        print('[Email] FIREBASE_SERVICE_ACCOUNT not set — skipping Firestore soccer fetch.')
        return []
    try:
        import firebase_admin
        from firebase_admin import credentials, firestore as fb_firestore
        cred = credentials.Certificate(json.loads(sa_json))
        app  = firebase_admin.initialize_app(cred, name='email_soccer')
        db   = fb_firestore.client(app)
        from google.cloud.firestore_v1.base_query import FieldFilter
        docs = db.collection('games').where(filter=FieldFilter('gameDate', '==', yesterday)).stream()
        games = []
        for d in docs:
            data = d.to_dict()
            if data.get('sport') in SOCCER_SPORTS and data.get('actualHomeScore') is not None:
                data.setdefault('league', data.get('sport', ''))
                games.append(data)
        firebase_admin.delete_app(app)
        games.sort(key=lambda g: g.get('gameTime', g.get('gameDate', '')))
        print(f'[Email] Firestore soccer: {len(games)} finished games for {yesterday}')
        return games
    except Exception as exc:
        print(f'[Email] Firestore soccer fetch error: {exc}')
        return []


def build_soccer_section(data: dict, yesterday: str, today_str: str,
                          firestore_results: list | None = None) -> str:
    # Use Firestore results (original predicted scores) when available; fall back to json
    if firestore_results is not None:
        results = firestore_results
    else:
        results = [r for r in data.get('recentResults', []) if r.get('gameDate') == yesterday]
        results.sort(key=lambda x: x.get('gameTime', ''))
    correct  = sum(1 for r in results
                   if pick_correct_soccer(r['predictedHomeScore'], r['predictedAwayScore'],
                                          r.get('actualHomeScore'), r.get('actualAwayScore')) is True)
    total    = len(results)

    upcoming = [u for u in data.get('upcoming', []) if u.get('gameDate') == today_str]
    upcoming.sort(key=lambda x: abs(x.get('homeWinProb', 0.5) - 0.5), reverse=True)
    top_picks = upcoming[:8]

    # Results table
    rows = ''
    for r in results:
        h_pred, a_pred = r['predictedHomeScore'], r['predictedAwayScore']
        h_act,  a_act  = r.get('actualHomeScore'), r.get('actualAwayScore')
        ok  = pick_correct_soccer(h_pred, a_pred, h_act, a_act)
        bg  = '#d4edda' if ok else '#f8d7da'
        rows += f"""
        <tr style="background:{bg}">
          <td style="{TD}">{r.get('league','')}</td>
          <td style="{TD}">{r.get('awayTeam','')} @ {r.get('homeTeam','')}</td>
          <td style="{TD};text-align:center">{a_pred:.1f}–{h_pred:.1f}</td>
          <td style="{TD};text-align:center;font-weight:bold">{a_act}–{h_act}</td>
          <td style="{TD};text-align:center">{'✅' if ok else '❌'}</td>
        </tr>"""

    if total:
        pct = round(correct / total * 100)
        results_html = f"""
        <p style="font-size:17px;font-weight:bold;color:{summary_color(pct)}">{correct}/{total} correct ({pct}%)</p>
        <table style="border-collapse:collapse;width:100%;font-size:14px">
          <thead><tr style="{TABLE_HEADER_STYLE}">
            <th style="padding:8px;text-align:left">League</th>
            <th style="padding:8px;text-align:left">Match</th>
            <th style="padding:8px;text-align:center">Predicted</th>
            <th style="padding:8px;text-align:center">Actual</th>
            <th style="padding:8px"></th>
          </tr></thead>
          <tbody>{rows}</tbody>
        </table>"""
    else:
        results_html = '<p style="color:#666">No games tracked yesterday.</p>'

    # Today's picks
    pick_rows = ''
    for u in top_picks:
        wp       = u.get('homeWinProb', 0.5)
        home_fav = wp >= 0.5
        fav      = u['homeTeam'] if home_fav else u['awayTeam']
        und      = u['awayTeam'] if home_fav else u['homeTeam']
        fav_pct  = round(wp * 100) if home_fav else round((1 - wp) * 100)
        kickoff  = u.get('gameTime', '')[:16].replace('T', ' ') + ' UTC'
        cc       = '#28a745' if fav_pct >= 65 else ('#856404' if fav_pct >= 55 else '#6c757d')
        h_pred   = u.get('predictedHomeScore', 0)
        a_pred   = u.get('predictedAwayScore', 0)
        pred_str = f'{a_pred:.2f}–{h_pred:.2f}' if h_pred or a_pred else '—'
        pick_rows += f"""
        <tr>
          <td style="{TD}">{u.get('league','')}</td>
          <td style="{TD}">{u.get('awayTeam','')} @ {u.get('homeTeam','')}</td>
          <td style="{TD};color:#666;font-size:13px">{kickoff}</td>
          <td style="{TD};text-align:center;color:#555;font-size:13px">{pred_str}</td>
          <td style="{TD};font-weight:bold;color:{cc}">{fav} ({fav_pct}%)</td>
        </tr>"""

    if top_picks:
        picks_html = f"""
        <table style="border-collapse:collapse;width:100%;font-size:14px">
          <thead><tr style="{TABLE_HEADER_STYLE}">
            <th style="padding:8px;text-align:left">League</th>
            <th style="padding:8px;text-align:left">Match</th>
            <th style="padding:8px;text-align:left">Kickoff</th>
            <th style="padding:8px;text-align:center">Predicted</th>
            <th style="padding:8px;text-align:left">Model Pick</th>
          </tr></thead>
          <tbody>{pick_rows}</tbody>
        </table>"""
    else:
        picks_html = '<p style="color:#666">No upcoming matches today.</p>'

    return f"""
    <h3 style="border-bottom:2px solid #1a1a2e;padding-bottom:6px">
      ⚽ Soccer &nbsp;<span style="font-size:14px;color:#666">Yesterday ({yesterday})</span>
    </h3>
    {results_html}
    <h3 style="border-bottom:2px solid #1a1a2e;padding-bottom:6px;margin-top:24px">
      ⚽ Soccer Top Picks &nbsp;<span style="font-size:14px;color:#666">Today ({today_str})</span>
    </h3>
    {picks_html}"""


# ── MLB section ───────────────────────────────────────────────────────────────

def fetch_mlb_from_firestore(yesterday_et: str) -> list:
    """Return all MLB game docs from Firestore whose gameTime falls on `yesterday_et` in Eastern time."""
    sa_json = os.environ.get('FIREBASE_SERVICE_ACCOUNT')
    if not sa_json:
        print('[Email] FIREBASE_SERVICE_ACCOUNT not set — skipping Firestore MLB fetch.')
        return []
    try:
        import firebase_admin
        from firebase_admin import credentials, firestore as fb_firestore
        cred = credentials.Certificate(json.loads(sa_json))
        app  = firebase_admin.initialize_app(cred, name='email_mlb')
        db   = fb_firestore.client(app)
        from google.cloud.firestore_v1.base_query import FieldFilter
        # MLB gameDate stored as UTC — late games can roll into the next UTC date
        tomorrow_utc = (datetime.strptime(yesterday_et, '%Y-%m-%d') + timedelta(days=1)).strftime('%Y-%m-%d')
        docs = db.collection('games').where(filter=FieldFilter('gameDate', 'in', [yesterday_et, tomorrow_utc])).stream()
        games = [d.to_dict() for d in docs
                 if d.to_dict().get('sport') == 'MLB'
                 and _et_date(d.to_dict().get('gameTime', '')) == yesterday_et]
        firebase_admin.delete_app(app)
        print(f'[Email] Firestore: {len(games)} MLB games for {yesterday_et} (ET)')
        return games
    except Exception as exc:
        print(f'[Email] Firestore MLB fetch error: {exc}')
        return []


def build_mlb_section_firestore(games: list, yesterday: str) -> str:
    if not games:
        return ''

    games.sort(key=lambda g: g.get('gameTime', ''))

    rows    = ''
    correct = 0
    total   = 0
    for g in games:
        away      = g.get('awayTeam', '')
        home      = g.get('homeTeam', '')
        pick      = g.get('pick', '')
        h_pred    = g.get('predictedHomeScore', 0)
        a_pred    = g.get('predictedAwayScore', 0)
        pred_str  = f'{a_pred:.2f}–{h_pred:.2f}'
        h_act     = g.get('actualHomeScore')
        a_act     = g.get('actualAwayScore')

        if h_act is not None and a_act is not None:
            ok         = pick_correct_mlb(pick, away, home, a_act, h_act)
            actual_str = f'{a_act}–{h_act}'
            icon       = '✅' if ok else '❌'
            bg         = '#d4edda' if ok else '#f8d7da'
            if ok is not None:
                total += 1
                if ok: correct += 1
        else:
            ok, actual_str, icon, bg = None, 'Pending', '⏳', '#fff'

        rows += f"""
        <tr style="background:{bg}">
          <td style="{TD}">{away} @ {home}</td>
          <td style="{TD};font-weight:bold">{pick}</td>
          <td style="{TD};font-size:12px;color:#555">{pred_str}</td>
          <td style="{TD};text-align:center">{actual_str}</td>
          <td style="{TD};text-align:center">{icon}</td>
        </tr>"""

    if total:
        pct     = round(correct / total * 100)
        summary = f'<p style="font-size:17px;font-weight:bold;color:{summary_color(pct)}">{correct}/{total} correct ({pct}%)</p>'
    else:
        summary = ''

    return f"""
    <h3 style="border-bottom:2px solid #1a1a2e;padding-bottom:6px;margin-top:24px">
      ⚾ MLB &nbsp;<span style="font-size:14px;color:#666">Yesterday ({yesterday})</span>
    </h3>
    {summary}
    <table style="border-collapse:collapse;width:100%;font-size:14px">
      <thead><tr style="{TABLE_HEADER_STYLE}">
        <th style="padding:8px;text-align:left">Matchup</th>
        <th style="padding:8px;text-align:left">Pick</th>
        <th style="padding:8px;text-align:left">Predicted</th>
        <th style="padding:8px;text-align:center">Actual</th>
        <th style="padding:8px"></th>
      </tr></thead>
      <tbody>{rows}</tbody>
    </table>"""


def fetch_mlb_actuals(yesterday_dt: datetime) -> dict:
    """Return {(away_name, home_name): (away_score, home_score)} for finished games."""
    try:
        import statsapi
        date_str = yesterday_dt.strftime('%m/%d/%Y')
        games    = statsapi.schedule(date=date_str)
        result   = {}
        for g in games:
            if g.get('status') == 'Final':
                result[(g['away_name'], g['home_name'])] = (g['away_score'], g['home_score'])
        return result
    except Exception as exc:
        print(f'[Email] MLB statsapi error: {exc}')
        return {}


def build_mlb_section_with_actuals(picks: list, yesterday: str, actuals: dict) -> str:
    """Build MLB email section using pre-fetched actuals dict.
    `picks` should already be yesterday's archived picks — no date filtering needed."""
    if not picks:
        return ''
    return _render_mlb_section(picks, yesterday, actuals)


def build_mlb_section(picks: list, yesterday_et: str, yesterday_dt: datetime) -> str:
    if not picks:
        return ''

    # Filter to yesterday's games using ET date to avoid UTC midnight mismatch
    yesterday_picks = [p for p in picks if _et_date(p.get('gameTime', '')) == yesterday_et]
    if not yesterday_picks:
        yesterday_picks = picks

    actuals = fetch_mlb_actuals(yesterday_dt)
    return _render_mlb_section(yesterday_picks, yesterday, actuals)


def _render_mlb_section(yesterday_picks: list, yesterday: str, actuals: dict) -> str:

    rows    = ''
    correct = 0
    total   = 0
    for p in yesterday_picks:
        away     = p.get('awayTeam', '')
        home     = p.get('homeTeam', '')
        pick     = p.get('pick', '')
        pred_str = p.get('predictedScore', '')
        conf     = p.get('confidence', '')
        wp_pct   = round(p.get('winProb', 0) * 100)

        act = actuals.get((away, home))
        if act:
            a_score, h_score = act
            ok = pick_correct_mlb(pick, away, home, a_score, h_score)
            actual_str = f'{a_score}–{h_score}'
            icon = '✅' if ok else '❌'
            bg   = '#d4edda' if ok else '#f8d7da'
            if ok is not None:
                total += 1
                if ok: correct += 1
        else:
            ok, a_score, h_score = None, None, None
            actual_str = 'Pending'
            icon = '⏳'
            bg   = '#fff'

        rows += f"""
        <tr style="background:{bg}">
          <td style="{TD}">{away} @ {home}</td>
          <td style="{TD};font-weight:bold">{pick}</td>
          <td style="{TD};font-size:12px;color:#555">{pred_str}</td>
          <td style="{TD};text-align:center">{actual_str}</td>
          <td style="{TD};text-align:center">{icon}</td>
        </tr>"""

    if total:
        pct = round(correct / total * 100)
        summary = f'<p style="font-size:17px;font-weight:bold;color:{summary_color(pct)}">{correct}/{total} correct ({pct}%)</p>'
    else:
        summary = ''

    return f"""
    <h3 style="border-bottom:2px solid #1a1a2e;padding-bottom:6px;margin-top:24px">
      ⚾ MLB &nbsp;<span style="font-size:14px;color:#666">Yesterday ({yesterday})</span>
    </h3>
    {summary}
    <table style="border-collapse:collapse;width:100%;font-size:14px">
      <thead><tr style="{TABLE_HEADER_STYLE}">
        <th style="padding:8px;text-align:left">Matchup</th>
        <th style="padding:8px;text-align:left">Pick</th>
        <th style="padding:8px;text-align:left">Predicted Score</th>
        <th style="padding:8px;text-align:center">Actual</th>
        <th style="padding:8px"></th>
      </tr></thead>
      <tbody>{rows}</tbody>
    </table>"""


# ── NFL section ───────────────────────────────────────────────────────────────

def build_nfl_section(picks: list) -> str:
    if not picks:
        return ''

    top  = picks[:6]
    rows = ''
    for p in top:
        home = p['homeTeam']
        away = p['awayTeam']
        pick = p['pick']
        wp   = round(p['winProb'] * 100)
        h_sc = p['homePredicted']
        a_sc = p['awayPredicted']
        conf = p.get('confidence', '')
        se   = p.get('spreadEdge')
        vs   = p.get('vegasSpread')
        if se is not None and vs is not None:
            cover  = home if se >= 0 else away
            vs_str = f'-{vs:.1f}' if vs > 0 else f'+{abs(vs):.1f}'
            bet_str = f'{cover} {vs_str} · edge {se:+.1f}'
            cc = '#28a745' if abs(se) >= 7 else ('#856404' if abs(se) >= 4 else '#6c757d')
        else:
            bet_str = pick
            cc = '#28a745' if wp >= 70 else ('#856404' if wp >= 60 else '#6c757d')
        rows += f"""
        <tr>
          <td style="{TD}">{away} @ {home}</td>
          <td style="{TD};font-weight:bold;color:{cc}">{bet_str}</td>
          <td style="{TD};text-align:center;color:#555">{a_sc}–{h_sc}</td>
          <td style="{TD};text-align:center;font-size:12px">{conf}</td>
        </tr>"""

    return f"""
    <h3 style="border-bottom:2px solid #1a1a2e;padding-bottom:6px;margin-top:24px">
      🏈 NFL Top Picks &nbsp;<span style="font-size:14px;color:#666">This Week</span>
    </h3>
    <table style="border-collapse:collapse;width:100%;font-size:14px">
      <thead><tr style="{TABLE_HEADER_STYLE}">
        <th style="padding:8px;text-align:left">Matchup</th>
        <th style="padding:8px;text-align:left">Bet / Edge</th>
        <th style="padding:8px;text-align:center">Predicted Score</th>
        <th style="padding:8px;text-align:center">Confidence</th>
      </tr></thead>
      <tbody>{rows}</tbody>
    </table>"""


# ── NFL results section ───────────────────────────────────────────────────────

def fetch_nfl_from_firestore(target_dates: list) -> list:
    """Return finished NFL games from Firestore for any of the given game dates."""
    sa_json = os.environ.get('FIREBASE_SERVICE_ACCOUNT')
    if not sa_json:
        print('[Email] FIREBASE_SERVICE_ACCOUNT not set — skipping Firestore NFL fetch.')
        return []
    try:
        import firebase_admin
        from firebase_admin import credentials, firestore as fb_firestore
        cred = credentials.Certificate(json.loads(sa_json))
        app  = firebase_admin.initialize_app(cred, name='email_nfl')
        db   = fb_firestore.client(app)
        from google.cloud.firestore_v1.base_query import FieldFilter
        docs = db.collection('games').where(filter=FieldFilter('gameDate', 'in', target_dates[:10])).stream()
        games = []
        for d in docs:
            data = d.to_dict()
            if data.get('sport') == 'NFL' and data.get('actualHomeScore') is not None:
                games.append(data)
        firebase_admin.delete_app(app)
        games.sort(key=lambda g: g.get('gameDate', '') + g.get('gameTime', ''))
        print(f'[Email] Firestore NFL: {len(games)} finished games')
        return games
    except Exception as exc:
        print(f'[Email] Firestore NFL fetch error: {exc}')
        return []


def build_nfl_results_section(games: list) -> str:
    if not games:
        return ''

    dates    = sorted(set(g.get('gameDate', '') for g in games))
    date_lbl = dates[-1] if len(dates) == 1 else f'{dates[0]} – {dates[-1]}'

    correct = total = 0
    rows = ''
    for g in games:
        away   = g.get('awayTeam', '')
        home   = g.get('homeTeam', '')
        pick   = g.get('pick', '')
        h_pred = g.get('predictedHomeScore', 0)
        a_pred = g.get('predictedAwayScore', 0)
        h_act  = g.get('actualHomeScore')
        a_act  = g.get('actualAwayScore')
        wp     = round(g.get('winProb', 0) * 100)

        ok   = pick_correct_mlb(pick, away, home, a_act, h_act)
        bg   = '#d4edda' if ok else '#f8d7da'
        icon = '✅' if ok else '❌'
        if ok is not None:
            total += 1
            if ok: correct += 1

        rows += f"""
        <tr style="background:{bg}">
          <td style="{TD}">{away} @ {home}</td>
          <td style="{TD};font-weight:bold">{pick} ({wp}%)</td>
          <td style="{TD};font-size:12px;color:#555">{a_pred:.1f}–{h_pred:.1f}</td>
          <td style="{TD};text-align:center">{a_act}–{h_act}</td>
          <td style="{TD};text-align:center">{icon}</td>
        </tr>"""

    if total:
        pct     = round(correct / total * 100)
        summary = f'<p style="font-size:17px;font-weight:bold;color:{summary_color(pct)}">{correct}/{total} correct ({pct}%)</p>'
    else:
        summary = ''

    return f"""
    <h3 style="border-bottom:2px solid #1a1a2e;padding-bottom:6px;margin-top:24px">
      🏈 NFL &nbsp;<span style="font-size:14px;color:#666">Recent Results ({date_lbl})</span>
    </h3>
    {summary}
    <table style="border-collapse:collapse;width:100%;font-size:14px">
      <thead><tr style="{TABLE_HEADER_STYLE}">
        <th style="padding:8px;text-align:left">Matchup</th>
        <th style="padding:8px;text-align:left">Pick</th>
        <th style="padding:8px;text-align:left">Predicted</th>
        <th style="padding:8px;text-align:center">Actual</th>
        <th style="padding:8px"></th>
      </tr></thead>
      <tbody>{rows}</tbody>
    </table>"""


# ── NCAAF section ────────────────────────────────────────────────────────────

def fetch_ncaaf_from_firestore(yesterday: str) -> list:
    """Return yesterday's finished NCAAF games from Firestore."""
    sa_json = os.environ.get('FIREBASE_SERVICE_ACCOUNT')
    if not sa_json:
        print('[Email] FIREBASE_SERVICE_ACCOUNT not set — skipping Firestore NCAAF fetch.')
        return []
    try:
        import firebase_admin
        from firebase_admin import credentials, firestore as fb_firestore
        cred = credentials.Certificate(json.loads(sa_json))
        app  = firebase_admin.initialize_app(cred, name='email_ncaaf')
        db   = fb_firestore.client(app)
        from google.cloud.firestore_v1.base_query import FieldFilter
        docs = db.collection('games').where(filter=FieldFilter('gameDate', '==', yesterday)).stream()
        games = []
        for d in docs:
            data = d.to_dict()
            if data.get('sport') == 'NCAAF' and data.get('actualHomeScore') is not None:
                games.append(data)
        firebase_admin.delete_app(app)
        games.sort(key=lambda g: g.get('gameTime', ''))
        print(f'[Email] Firestore NCAAF: {len(games)} finished games for {yesterday}')
        return games
    except Exception as exc:
        print(f'[Email] Firestore NCAAF fetch error: {exc}')
        return []


def build_ncaaf_results_section(games: list, yesterday: str) -> str:
    if not games:
        return ''

    correct = total = 0
    rows = ''
    for g in games:
        away   = g.get('awayTeam', '')
        home   = g.get('homeTeam', '')
        pick   = g.get('pick', '')
        h_pred = g.get('predictedHomeScore', 0)
        a_pred = g.get('predictedAwayScore', 0)
        h_act  = g.get('actualHomeScore')
        a_act  = g.get('actualAwayScore')
        wp     = round(g.get('winProb', 0) * 100)
        conf   = g.get('confidence', '')

        ok  = pick_correct_mlb(pick, away, home, a_act, h_act)
        bg  = '#d4edda' if ok else '#f8d7da'
        icon = '✅' if ok else '❌'
        if ok is not None:
            total += 1
            if ok: correct += 1

        rows += f"""
        <tr style="background:{bg}">
          <td style="{TD}">{away} @ {home}</td>
          <td style="{TD};font-weight:bold">{pick} ({wp}%)</td>
          <td style="{TD};font-size:12px;color:#555">{a_pred:.1f}–{h_pred:.1f}</td>
          <td style="{TD};text-align:center">{a_act}–{h_act}</td>
          <td style="{TD};text-align:center">{icon}</td>
        </tr>"""

    if total:
        pct     = round(correct / total * 100)
        summary = f'<p style="font-size:17px;font-weight:bold;color:{summary_color(pct)}">{correct}/{total} correct ({pct}%)</p>'
    else:
        summary = ''

    return f"""
    <h3 style="border-bottom:2px solid #1a1a2e;padding-bottom:6px;margin-top:24px">
      🏈 College Football &nbsp;<span style="font-size:14px;color:#666">Yesterday ({yesterday})</span>
    </h3>
    {summary}
    <table style="border-collapse:collapse;width:100%;font-size:14px">
      <thead><tr style="{TABLE_HEADER_STYLE}">
        <th style="padding:8px;text-align:left">Matchup</th>
        <th style="padding:8px;text-align:left">Pick</th>
        <th style="padding:8px;text-align:left">Predicted</th>
        <th style="padding:8px;text-align:center">Actual</th>
        <th style="padding:8px"></th>
      </tr></thead>
      <tbody>{rows}</tbody>
    </table>"""


def build_ncaaf_picks_section(picks: list) -> str:
    if not picks:
        return ''

    now = datetime.now(timezone.utc)
    upcoming = []
    for p in picks:
        try:
            gt = datetime.fromisoformat(p.get('gameTime', '').replace('Z', '+00:00'))
            if gt >= now:
                upcoming.append((gt, p))
        except (ValueError, AttributeError):
            upcoming.append((now, p))

    upcoming.sort(key=lambda x: x[0])
    top = [p for _, p in upcoming[:8]]
    if not top:
        return ''

    rows = ''
    for p in top:
        home  = p['homeTeam']
        away  = p['awayTeam']
        pick  = p['pick']
        wp    = round(p['winProb'] * 100)
        h_sc  = p.get('predictedHomeScore', 0)
        a_sc  = p.get('predictedAwayScore', 0)
        conf  = p.get('confidence', '')
        cc    = '#28a745' if wp >= 70 else ('#856404' if wp >= 60 else '#6c757d')
        try:
            gt_str = datetime.fromisoformat(p['gameTime'].replace('Z', '+00:00')).strftime('%a %-m/%-d %-I %p UTC')
        except Exception:
            gt_str = ''
        rows += f"""
        <tr>
          <td style="{TD}">{away} @ {home}</td>
          <td style="{TD};color:#555;font-size:12px">{gt_str}</td>
          <td style="{TD};font-weight:bold;color:{cc}">{pick} ({wp}%)</td>
          <td style="{TD};text-align:center;color:#555">{a_sc:.1f}–{h_sc:.1f}</td>
          <td style="{TD};text-align:center;font-size:12px">{conf}</td>
        </tr>"""

    return f"""
    <h3 style="border-bottom:2px solid #1a1a2e;padding-bottom:6px;margin-top:24px">
      🏈 College Football Picks &nbsp;<span style="font-size:14px;color:#666">Upcoming</span>
    </h3>
    <table style="border-collapse:collapse;width:100%;font-size:14px">
      <thead><tr style="{TABLE_HEADER_STYLE}">
        <th style="padding:8px;text-align:left">Matchup</th>
        <th style="padding:8px;text-align:left">Kickoff</th>
        <th style="padding:8px;text-align:left">Pick</th>
        <th style="padding:8px;text-align:center">Predicted Score</th>
        <th style="padding:8px;text-align:center">Confidence</th>
      </tr></thead>
      <tbody>{rows}</tbody>
    </table>"""


# ── NHL section ──────────────────────────────────────────────────────────────

def fetch_nhl_from_firestore(yesterday: str) -> list:
    """Return yesterday's finished NHL games from Firestore."""
    sa_json = os.environ.get('FIREBASE_SERVICE_ACCOUNT')
    if not sa_json:
        return []
    try:
        import firebase_admin
        from firebase_admin import credentials, firestore as fb_firestore
        cred = credentials.Certificate(json.loads(sa_json))
        app  = firebase_admin.initialize_app(cred, name='email_nhl')
        db   = fb_firestore.client(app)
        from google.cloud.firestore_v1.base_query import FieldFilter
        docs = db.collection('games').where(filter=FieldFilter('gameDate', '==', yesterday)).stream()
        games = []
        for d in docs:
            data = d.to_dict()
            if data.get('sport') == 'NHL' and data.get('actualHomeScore') is not None:
                games.append(data)
        firebase_admin.delete_app(app)
        games.sort(key=lambda g: g.get('gameTime', ''))
        print(f'[Email] Firestore NHL: {len(games)} finished games for {yesterday}')
        return games
    except Exception as exc:
        print(f'[Email] Firestore NHL fetch error: {exc}')
        return []


def build_nhl_results_section(games: list, yesterday: str) -> str:
    if not games:
        return ''

    correct = total = 0
    rows = ''
    for g in games:
        away   = g.get('awayTeam', '')
        home   = g.get('homeTeam', '')
        pick   = g.get('pick', '')
        h_pred = g.get('predictedHomeScore', 0)
        a_pred = g.get('predictedAwayScore', 0)
        h_act  = g.get('actualHomeScore')
        a_act  = g.get('actualAwayScore')
        wp     = round(g.get('winProb', 0) * 100)

        ok   = pick_correct_mlb(pick, away, home, a_act, h_act)
        bg   = '#d4edda' if ok else '#f8d7da'
        icon = '✅' if ok else '❌'
        if ok is not None:
            total += 1
            if ok: correct += 1

        rows += f"""
        <tr style="background:{bg}">
          <td style="{TD}">{away} @ {home}</td>
          <td style="{TD};font-weight:bold">{pick} ({wp}%)</td>
          <td style="{TD};font-size:12px;color:#555">{a_pred:.2f}–{h_pred:.2f}</td>
          <td style="{TD};text-align:center">{a_act}–{h_act}</td>
          <td style="{TD};text-align:center">{icon}</td>
        </tr>"""

    if total:
        pct     = round(correct / total * 100)
        summary = f'<p style="font-size:17px;font-weight:bold;color:{summary_color(pct)}">{correct}/{total} correct ({pct}%)</p>'
    else:
        summary = ''

    return f"""
    <h3 style="border-bottom:2px solid #1a1a2e;padding-bottom:6px;margin-top:24px">
      🏒 NHL &nbsp;<span style="font-size:14px;color:#666">Yesterday ({yesterday})</span>
    </h3>
    {summary}
    <table style="border-collapse:collapse;width:100%;font-size:14px">
      <thead><tr style="{TABLE_HEADER_STYLE}">
        <th style="padding:8px;text-align:left">Matchup</th>
        <th style="padding:8px;text-align:left">Pick</th>
        <th style="padding:8px;text-align:left">Predicted</th>
        <th style="padding:8px;text-align:center">Actual</th>
        <th style="padding:8px"></th>
      </tr></thead>
      <tbody>{rows}</tbody>
    </table>"""


def build_nhl_picks_section(picks: list, today_et: str) -> str:
    """Show today's NHL picks (games whose gameTime falls on today in ET)."""
    from zoneinfo import ZoneInfo
    ET = ZoneInfo('America/New_York')
    today_games = []
    for p in picks:
        try:
            gt = datetime.fromisoformat(p.get('gameTime', '').replace('Z', '+00:00'))
            if gt.astimezone(ET).strftime('%Y-%m-%d') == today_et:
                today_games.append(p)
        except (ValueError, AttributeError):
            pass

    if not today_games:
        return ''

    today_games.sort(key=lambda p: p.get('winProb', 0), reverse=True)
    rows = ''
    for p in today_games:
        home  = p['homeTeam']
        away  = p['awayTeam']
        pick  = p['pick']
        wp    = round(p['winProb'] * 100)
        h_sc  = p.get('predictedHomeScore', 0)
        a_sc  = p.get('predictedAwayScore', 0)
        conf  = p.get('confidence', '')
        cc    = '#28a745' if wp >= 68 else ('#856404' if wp >= 60 else '#6c757d')
        try:
            gt_str = datetime.fromisoformat(p['gameTime'].replace('Z', '+00:00')).strftime('%I:%M %p UTC').lstrip('0')
        except Exception:
            gt_str = ''
        rows += f"""
        <tr>
          <td style="{TD}">{away} @ {home}</td>
          <td style="{TD};color:#555;font-size:12px">{gt_str}</td>
          <td style="{TD};font-weight:bold;color:{cc}">{pick} ({wp}%)</td>
          <td style="{TD};text-align:center;color:#555">{a_sc:.2f}–{h_sc:.2f}</td>
          <td style="{TD};text-align:center;font-size:12px">{conf}</td>
        </tr>"""

    return f"""
    <h3 style="border-bottom:2px solid #1a1a2e;padding-bottom:6px;margin-top:24px">
      🏒 NHL Picks &nbsp;<span style="font-size:14px;color:#666">Today ({today_et})</span>
    </h3>
    <table style="border-collapse:collapse;width:100%;font-size:14px">
      <thead><tr style="{TABLE_HEADER_STYLE}">
        <th style="padding:8px;text-align:left">Matchup</th>
        <th style="padding:8px;text-align:left">Puck Drop</th>
        <th style="padding:8px;text-align:left">Pick</th>
        <th style="padding:8px;text-align:center">Predicted Score</th>
        <th style="padding:8px;text-align:center">Confidence</th>
      </tr></thead>
      <tbody>{rows}</tbody>
    </table>"""


# ── NBA section ──────────────────────────────────────────────────────────────

def fetch_nba_from_firestore(yesterday_et: str) -> list:
    """Return yesterday's finished NBA games from Firestore."""
    sa_json = os.environ.get('FIREBASE_SERVICE_ACCOUNT')
    if not sa_json:
        return []
    try:
        import firebase_admin
        from firebase_admin import credentials, firestore as fb_firestore
        cred = credentials.Certificate(json.loads(sa_json))
        app  = firebase_admin.initialize_app(cred, name='email_nba')
        db   = fb_firestore.client(app)
        from google.cloud.firestore_v1.base_query import FieldFilter
        # NBA gameDate stored as UTC — late games can roll into the next UTC date
        tomorrow_utc = (datetime.strptime(yesterday_et, '%Y-%m-%d') + timedelta(days=1)).strftime('%Y-%m-%d')
        docs = db.collection('games').where(filter=FieldFilter('gameDate', 'in', [yesterday_et, tomorrow_utc])).stream()
        games = []
        for d in docs:
            data = d.to_dict()
            if data.get('sport') == 'NBA' and _et_date(data.get('gameTime', '')) == yesterday_et and data.get('actualHomeScore') is not None:
                games.append(data)
        firebase_admin.delete_app(app)
        games.sort(key=lambda g: g.get('gameTime', ''))
        print(f'[Email] Firestore NBA: {len(games)} finished games for {yesterday_et}')
        return games
    except Exception as exc:
        print(f'[Email] Firestore NBA fetch error: {exc}')
        return []


def build_nba_section(yest_games: list, picks: list, yesterday_et: str, today_et: str) -> str:
    parts = []

    # Yesterday's NBA results
    if yest_games:
        correct = total = 0
        rows = ''
        for g in yest_games:
            away   = g.get('awayTeam', '')
            home   = g.get('homeTeam', '')
            pick   = g.get('pick', '')
            h_pred = g.get('predictedHomeScore', 0)
            a_pred = g.get('predictedAwayScore', 0)
            h_act  = g.get('actualHomeScore')
            a_act  = g.get('actualAwayScore')
            wp     = round(g.get('winProb', 0) * 100)
            ok     = pick_correct_mlb(pick, away, home, a_act, h_act)
            bg     = '#d4edda' if ok else '#f8d7da'
            icon   = '✅' if ok else '❌'
            if ok is not None:
                total += 1
                if ok: correct += 1
            rows += f"""
            <tr style="background:{bg}">
              <td style="{TD}">{away} @ {home}</td>
              <td style="{TD};font-weight:bold">{pick} ({wp}%)</td>
              <td style="{TD};font-size:12px;color:#555">{int(a_pred)}–{int(h_pred)}</td>
              <td style="{TD};text-align:center">{a_act}–{h_act}</td>
              <td style="{TD};text-align:center">{icon}</td>
            </tr>"""
        summary = ''
        if total:
            pct     = round(correct / total * 100)
            summary = f'<p style="font-size:17px;font-weight:bold;color:{summary_color(pct)}">{correct}/{total} correct ({pct}%)</p>'
        parts.append(f"""
        <h3 style="border-bottom:2px solid #1a1a2e;padding-bottom:6px;margin-top:24px">
          🏀 NBA &nbsp;<span style="font-size:14px;color:#666">Yesterday ({yesterday_et})</span>
        </h3>
        {summary}
        <table style="border-collapse:collapse;width:100%;font-size:14px">
          <thead><tr style="{TABLE_HEADER_STYLE}">
            <th style="padding:8px;text-align:left">Matchup</th>
            <th style="padding:8px;text-align:left">Pick</th>
            <th style="padding:8px;text-align:left">Predicted</th>
            <th style="padding:8px;text-align:center">Actual</th>
            <th style="padding:8px"></th>
          </tr></thead>
          <tbody>{rows}</tbody>
        </table>""")

    # Today's NBA picks sorted by spread edge
    today_picks = []
    for p in picks:
        try:
            gt = datetime.fromisoformat(p.get('gameTime', '').replace('Z', '+00:00'))
            if gt.astimezone(ET).strftime('%Y-%m-%d') == today_et:
                today_picks.append(p)
        except (ValueError, AttributeError):
            pass
    today_picks.sort(key=lambda p: abs(p.get('spreadEdge') or 0), reverse=True)

    if today_picks:
        rows = ''
        for p in today_picks[:8]:
            home = p['homeTeam']
            away = p['awayTeam']
            pick = p['pick']
            wp   = round(p['winProb'] * 100)
            h_sc = round(p.get('predictedHomeScore', 0))
            a_sc = round(p.get('predictedAwayScore', 0))
            conf = p.get('confidence', '')
            se   = p.get('spreadEdge')
            vs   = p.get('vegasSpread')
            if se is not None and vs is not None:
                cover   = home if se >= 0 else away
                vs_str  = f'-{vs:.1f}' if vs > 0 else f'+{abs(vs):.1f}'
                bet_str = f'{cover} {vs_str} · edge {se:+.1f}'
                cc = '#28a745' if abs(se) >= 10 else ('#856404' if abs(se) >= 6 else '#6c757d')
            else:
                bet_str = pick
                cc = '#28a745' if wp >= 68 else ('#856404' if wp >= 60 else '#6c757d')
            try:
                gt_str = datetime.fromisoformat(p['gameTime'].replace('Z', '+00:00')).astimezone(ET).strftime('%-I:%M %p ET')
            except Exception:
                gt_str = ''
            rows += f"""
            <tr>
              <td style="{TD}">{away} @ {home}</td>
              <td style="{TD};color:#555;font-size:12px">{gt_str}</td>
              <td style="{TD};font-weight:bold;color:{cc}">{bet_str}</td>
              <td style="{TD};text-align:center;color:#555">{a_sc}–{h_sc}</td>
              <td style="{TD};text-align:center;font-size:12px">{conf}</td>
            </tr>"""
        parts.append(f"""
        <h3 style="border-bottom:2px solid #1a1a2e;padding-bottom:6px;margin-top:24px">
          🏀 NBA Picks &nbsp;<span style="font-size:14px;color:#666">Today ({today_et})</span>
        </h3>
        <table style="border-collapse:collapse;width:100%;font-size:14px">
          <thead><tr style="{TABLE_HEADER_STYLE}">
            <th style="padding:8px;text-align:left">Matchup</th>
            <th style="padding:8px;text-align:left">Tip-off (ET)</th>
            <th style="padding:8px;text-align:left">Bet / Edge</th>
            <th style="padding:8px;text-align:center">Predicted</th>
            <th style="padding:8px;text-align:center">Confidence</th>
          </tr></thead>
          <tbody>{rows}</tbody>
        </table>""")

    return '\n'.join(parts)


# ── NCAAM section ─────────────────────────────────────────────────────────────

def build_ncaam_picks_section(picks: list, today_et: str) -> str:
    today_picks = []
    for p in picks:
        try:
            gt = datetime.fromisoformat(p.get('gameTime', '').replace('Z', '+00:00'))
            if gt.astimezone(ET).strftime('%Y-%m-%d') == today_et:
                today_picks.append(p)
        except (ValueError, AttributeError):
            pass
    if not today_picks:
        return ''

    today_picks.sort(key=lambda p: p.get('winProb', 0), reverse=True)
    rows = ''
    for p in today_picks[:8]:
        home = p['homeTeam']
        away = p['awayTeam']
        pick = p['pick']
        wp   = round(p['winProb'] * 100)
        h_sc = p.get('predictedHomeScore', 0)
        a_sc = p.get('predictedAwayScore', 0)
        conf = p.get('confidence', '')
        cc   = '#28a745' if wp >= 68 else ('#856404' if wp >= 60 else '#6c757d')
        try:
            gt_str = datetime.fromisoformat(p['gameTime'].replace('Z', '+00:00')).astimezone(ET).strftime('%-I:%M %p ET')
        except Exception:
            gt_str = ''
        rows += f"""
        <tr>
          <td style="{TD}">{away} @ {home}</td>
          <td style="{TD};color:#555;font-size:12px">{gt_str}</td>
          <td style="{TD};font-weight:bold;color:{cc}">{pick} ({wp}%)</td>
          <td style="{TD};text-align:center;color:#555">{a_sc}–{h_sc}</td>
          <td style="{TD};text-align:center;font-size:12px">{conf}</td>
        </tr>"""

    return f"""
    <h3 style="border-bottom:2px solid #1a1a2e;padding-bottom:6px;margin-top:24px">
      🏀 College Basketball &nbsp;<span style="font-size:14px;color:#666">Today ({today_et})</span>
    </h3>
    <table style="border-collapse:collapse;width:100%;font-size:14px">
      <thead><tr style="{TABLE_HEADER_STYLE}">
        <th style="padding:8px;text-align:left">Matchup</th>
        <th style="padding:8px;text-align:left">Tip-off (ET)</th>
        <th style="padding:8px;text-align:left">Pick</th>
        <th style="padding:8px;text-align:center">Predicted</th>
        <th style="padding:8px;text-align:center">Confidence</th>
      </tr></thead>
      <tbody>{rows}</tbody>
    </table>"""


# ── Tweet drafts ─────────────────────────────────────────────────────────────

LEAGUE_FLAG = {
    'Premier League': '🏴󠁧󠁢󠁥󠁮󠁧󠁿',
    'La Liga':        '🇪🇸',
    'Serie A':        '🇮🇹',
    'Bundesliga':     '🇩🇪',
    'Ligue 1':        '🇫🇷',
}
CONF_EMOJI = {'Elite': '🔥', 'Strong': '💪', 'Lean': '📊'}

TWEET_BOX = (
    'background:#f8f9fa;border:1px solid #dee2e6;border-left:4px solid #1a1a2e;'
    'border-radius:4px;padding:14px 16px;font-family:"Courier New",monospace;'
    'font-size:13px;white-space:pre-wrap;line-height:1.6;margin-bottom:16px;color:#1a1a2e'
)


def _tweet_box(label: str, text: str) -> str:
    char_count = len(text)
    return f"""
    <p style="margin:8px 0 4px;font-weight:bold;font-size:13px;color:#555">{label} &nbsp;<span style="font-weight:normal;color:#aaa">{char_count}/280 chars</span></p>
    <div style="{TWEET_BOX}">{text}</div>"""


def build_tweet_drafts(
    soccer_data: dict | None,
    mlb_picks: list | None,
    mlb_actuals: dict,
    nfl_picks: list | None,
    yesterday: str,
    today_str: str,
    mlb_yest_games: list | None = None,
    ncaaf_yest_games: list | None = None,
    ncaaf_picks: list | None = None,
    nba_yest_games: list | None = None,
    nba_picks: list | None = None,
    ncaam_picks: list | None = None,
) -> str:
    now      = datetime.now(timezone.utc)
    date_lbl = now.strftime('%b %-d').replace(' 0', ' ')
    drafts   = []

    # ── Soccer tweet ─────────────────────────────────────────────────────────
    if soccer_data:
        results  = [r for r in soccer_data.get('recentResults', []) if r.get('gameDate') == yesterday]
        correct  = sum(1 for r in results
                       if pick_correct_soccer(r['predictedHomeScore'], r['predictedAwayScore'],
                                              r.get('actualHomeScore'), r.get('actualAwayScore')) is True)
        total    = len(results)

        upcoming = [u for u in soccer_data.get('upcoming', []) if u.get('gameDate') == today_str]
        upcoming.sort(key=lambda x: abs(x.get('homeWinProb', 0.5) - 0.5), reverse=True)
        top3     = upcoming[:4]

        lines = [f'⚽ Soccer — {date_lbl}', '']
        if total:
            pct = round(correct / total * 100)
            lines.append(f'Yesterday: {correct}/{total} ({pct}%) {"✅" if pct >= 55 else "❌"}')
            lines.append('')
        if top3:
            lines.append("Today's picks:")
            for u in top3:
                wp       = u.get('homeWinProb', 0.5)
                home_fav = wp >= 0.5
                fav      = u['homeTeam'] if home_fav else u['awayTeam']
                und      = u['awayTeam'] if home_fav else u['homeTeam']
                fav_pct  = round(wp * 100) if home_fav else round((1 - wp) * 100)
                flag     = LEAGUE_FLAG.get(u.get('league', ''), '⚽')
                h_pred   = u.get('predictedHomeScore', 0)
                a_pred   = u.get('predictedAwayScore', 0)
                # show as Away-Home so it reads left team first
                pred_str = f' ({a_pred:.2f}-{h_pred:.2f})' if h_pred or a_pred else ''
                lines.append(f'{flag} {fav} ({fav_pct}%){pred_str}')
            lines.append('')
        lines.append(f'Full model 👉 {SOCCER_URL}')
        lines.append('#Soccer #SoccerPicks #EPL #LaLiga')
        drafts.append(_tweet_box('⚽ Soccer — post anytime today', '\n'.join(lines)))

    # ── MLB tweet ────────────────────────────────────────────────────────────
    if mlb_picks or mlb_yest_games:
        # Morning recap — use Firestore games (have actuals embedded) when available
        mlb_correct = mlb_total = 0
        hit_lines   = []
        recap_source = mlb_yest_games or []
        for g in recap_source:
            pick  = g.get('pick', '')
            if not pick:
                continue
            away, home = g.get('awayTeam', ''), g.get('homeTeam', '')
            h_act = g.get('actualHomeScore')
            a_act = g.get('actualAwayScore')
            if h_act is not None and a_act is not None:
                ok = pick_correct_mlb(pick, away, home, a_act, h_act)
                if ok is not None:
                    mlb_total += 1
                    if ok:
                        mlb_correct += 1
                        odds = g.get('odds', '')
                        hit_lines.append(f'✅ {pick} ML {odds}')
        # Fallback: use actuals dict when no Firestore games
        if not recap_source and mlb_picks:
            for p in mlb_picks:
                away, home = p.get('awayTeam', ''), p.get('homeTeam', '')
                pick = p.get('pick', '')
                act  = mlb_actuals.get((away, home))
                if act:
                    ok = pick_correct_mlb(pick, away, home, act[0], act[1])
                    if ok is not None:
                        mlb_total += 1
                        if ok:
                            mlb_correct += 1
                            odds = p.get('odds', '')
                            hit_lines.append(f'✅ {pick} ML {odds}')

        lines = [f'⚾ MLB Model — {date_lbl}', '']
        if mlb_total:
            pct = round(mlb_correct / mlb_total * 100)
            lines.append(f'Yesterday: {mlb_correct}/{mlb_total} ({pct}%) {"✅" if pct >= 55 else "❌"}')
            if hit_lines:
                lines.append('')
                lines.extend(hit_lines[:3])
        lines.append('')
        lines.append(f"Today's picks drop ~3 PM ET 👇")
        lines.append(f'Full model + player props 👉 {MLB_URL}')
        lines.append('#MLB #BaseballPicks #SportsBetting')
        drafts.append(_tweet_box('⚾ MLB — post in the morning', '\n'.join(lines)))

        # Second MLB draft: today's picks (to post at ~3 PM after picks refresh)
        top_picks = sorted(mlb_picks, key=lambda p: p.get('rank', 99))[:5]
        lines2 = [f'⚾ MLB Picks — {date_lbl}', '']
        for p in top_picks:
            emoji    = CONF_EMOJI.get(p.get('confidence', ''), '📊')
            team     = p.get('pick', '')
            odds     = p.get('odds', '')
            wp       = round(p.get('winProb', 0) * 100)
            opp      = p.get('awayTeam') if p.get('homeTeam') == team else p.get('homeTeam')
            pred_raw = p.get('predictedScore', '')
            pred_str = f' · {pred_raw}' if pred_raw else ''
            lines2.append(f'{emoji} {team} ML ({odds}) vs {opp} — {wp}%{pred_str}')
        lines2.append('')
        lines2.append(f'Full model + props 👉 {MLB_URL}')
        lines2.append('#MLB #BaseballPicks')
        drafts.append(_tweet_box('⚾ MLB — post at ~3 PM ET when today\'s picks are fresh', '\n'.join(lines2)))

    # ── NCAAF tweet ──────────────────────────────────────────────────────────
    if ncaaf_yest_games or ncaaf_picks:
        ncaaf_correct = ncaaf_total = 0
        for g in (ncaaf_yest_games or []):
            pick  = g.get('pick', '')
            away, home = g.get('awayTeam', ''), g.get('homeTeam', '')
            h_act = g.get('actualHomeScore')
            a_act = g.get('actualAwayScore')
            if h_act is not None and a_act is not None:
                ok = pick_correct_mlb(pick, away, home, a_act, h_act)
                if ok is not None:
                    ncaaf_total += 1
                    if ok: ncaaf_correct += 1

        now_utc  = datetime.now(timezone.utc)
        upcoming = []
        for p in (ncaaf_picks or []):
            try:
                gt = datetime.fromisoformat(p.get('gameTime', '').replace('Z', '+00:00'))
                if gt >= now_utc:
                    upcoming.append(p)
            except (ValueError, AttributeError):
                pass
        upcoming.sort(key=lambda p: p.get('winProb', 0), reverse=True)

        lines = [f'🏈 NCAAF Model — {date_lbl}', '']
        if ncaaf_total:
            pct = round(ncaaf_correct / ncaaf_total * 100)
            lines.append(f'Yesterday: {ncaaf_correct}/{ncaaf_total} ({pct}%) {"✅" if pct >= 55 else "❌"}')
            lines.append('')
        if upcoming:
            lines.append("Today's picks:")
            for p in upcoming[:4]:
                emoji = CONF_EMOJI.get(p.get('confidence', ''), '📊')
                pick  = p.get('pick', '')
                wp    = round(p.get('winProb', 0) * 100)
                opp   = p.get('awayTeam') if p.get('homeTeam') == pick else p.get('homeTeam')
                h_sc  = p.get('predictedHomeScore', 0)
                a_sc  = p.get('predictedAwayScore', 0)
                pred_str = f' ({a_sc:.1f}-{h_sc:.1f})' if h_sc or a_sc else ''
                lines.append(f'{emoji} {pick} vs {opp} — {wp}%{pred_str}')
            lines.append('')
        lines.append(f'Full picks 👉 {MLB_URL}')
        lines.append('#NCAAF #CollegeFootball #CFB #SportsBetting')
        drafts.append(_tweet_box('🏈 NCAAF — post Thursday–Saturday morning', '\n'.join(lines)))

    # ── NFL tweet ────────────────────────────────────────────────────────────
    if nfl_picks:
        top  = nfl_picks[:5]
        lines = [f'🏈 NFL Picks — {date_lbl}', '']
        for p in top:
            emoji = CONF_EMOJI.get(p.get('confidence', ''), '📊')
            pick  = p['pick']
            opp   = p['awayTeam'] if p['homeTeam'] == pick else p['homeTeam']
            se    = p.get('spreadEdge')
            vs    = p.get('vegasSpread')
            if se is not None and vs is not None:
                cover = pick if (se >= 0 and p['homeTeam'] == pick) or (se < 0 and p['awayTeam'] == pick) else opp
                lines.append(f'{emoji} {cover} · edge {se:+.1f} pts vs Vegas')
            else:
                wp = round(p['winProb'] * 100)
                lines.append(f'{emoji} {pick} vs {opp} — {wp}%')
        lines.append('')
        lines.append(f'Full picks 👉 {MLB_URL}')
        lines.append('#NFL #NFLPicks #SportsBetting')
        drafts.append(_tweet_box('🏈 NFL — post Thursday or Sunday morning', '\n'.join(lines)))

    # ── NBA tweet ────────────────────────────────────────────────────────────
    if nba_picks or nba_yest_games:
        nba_correct = nba_total = 0
        for g in (nba_yest_games or []):
            pick = g.get('pick', '')
            away, home = g.get('awayTeam', ''), g.get('homeTeam', '')
            h_act = g.get('actualHomeScore')
            a_act = g.get('actualAwayScore')
            if h_act is not None and a_act is not None:
                ok = pick_correct_mlb(pick, away, home, a_act, h_act)
                if ok is not None:
                    nba_total += 1
                    if ok: nba_correct += 1

        top_nba = sorted(nba_picks or [], key=lambda p: abs(p.get('spreadEdge') or 0), reverse=True)[:5]
        lines   = [f'🏀 NBA Picks — {date_lbl}', '']
        if nba_total:
            pct = round(nba_correct / nba_total * 100)
            lines.append(f'Yesterday: {nba_correct}/{nba_total} ({pct}%) {"✅" if pct >= 55 else "❌"}')
            lines.append('')
        if top_nba:
            lines.append("Today's top edges:")
            for p in top_nba:
                emoji = CONF_EMOJI.get(p.get('confidence', ''), '📊')
                home, away = p['homeTeam'], p['awayTeam']
                se   = p.get('spreadEdge')
                vs   = p.get('vegasSpread')
                if se is not None and vs is not None:
                    cover = home if se >= 0 else away
                    lines.append(f'{emoji} {cover} · edge {se:+.1f} pts')
                else:
                    pick = p['pick']
                    wp   = round(p['winProb'] * 100)
                    opp  = away if home == pick else home
                    lines.append(f'{emoji} {pick} vs {opp} — {wp}%')
            lines.append('')
        lines.append(f'Full model 👉 {MLB_URL}')
        lines.append('#NBA #NBAPicksAndParlays #SportsBetting')
        drafts.append(_tweet_box('🏀 NBA — post each morning', '\n'.join(lines)))

    # ── NCAAM tweet ──────────────────────────────────────────────────────────
    if ncaam_picks:
        now_utc  = datetime.now(timezone.utc)
        upcoming = [p for p in ncaam_picks
                    if datetime.fromisoformat(p.get('gameTime', '').replace('Z', '+00:00')) >= now_utc]
        upcoming.sort(key=lambda p: p.get('winProb', 0), reverse=True)
        if upcoming:
            lines = [f'🏀 College Hoops Picks — {date_lbl}', '']
            for p in upcoming[:5]:
                emoji = CONF_EMOJI.get(p.get('confidence', ''), '📊')
                pick  = p.get('pick', '')
                opp   = p.get('awayTeam') if p.get('homeTeam') == pick else p.get('homeTeam')
                wp    = round(p.get('winProb', 0) * 100)
                lines.append(f'{emoji} {pick} vs {opp} — {wp}%')
            lines.append('')
            lines.append(f'Full model 👉 {MLB_URL}')
            lines.append('#NCAAM #CollegeBasketball #SportsBetting')
            drafts.append(_tweet_box('🏀 NCAAM — post each morning during season', '\n'.join(lines)))

    if not drafts:
        return ''

    return f"""
    <h3 style="border-bottom:2px solid #1a1a2e;padding-bottom:6px;margin-top:32px">
      📋 Ready-to-Post Tweets
    </h3>
    <p style="color:#555;font-size:13px;margin-top:0">Copy and paste — each box is one tweet. Edit as you like before posting.</p>
    {''.join(drafts)}"""


# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    if not GMAIL_USER or not GMAIL_PASS:
        print('[Email] GMAIL_USER / GMAIL_APP_PASSWORD not set — skipping.')
        sys.exit(0)

    now          = datetime.now(timezone.utc)
    now_et       = now.astimezone(ET)
    yesterday_dt = now - timedelta(days=1)
    # Always use ET-based dates so a late-night game (e.g. 11 PM ET = next UTC day)
    # appears under the correct calendar date.
    yesterday_et = (now_et - timedelta(days=1)).strftime('%Y-%m-%d')
    yesterday    = yesterday_et   # alias — keep variable name for compatibility
    today_et     = now_et.strftime('%Y-%m-%d')
    today_str    = today_et       # alias for soccer section
    date_hdr     = now_et.strftime('%A, %B %d, %Y').replace(' 0', ' ')

    sections          = []
    soccer_data       = None
    mlb_picks_yest    = None   # yesterday's picks — used for results section
    mlb_picks_today   = None   # today's picks — used for tweet drafts
    mlb_actuals       = {}
    nfl_picks         = None

    # Soccer
    if os.path.exists(TODAY_PATH):
        with open(TODAY_PATH, encoding='utf-8') as f:
            soccer_data = json.load(f)
        soccer_fs = fetch_soccer_from_firestore(yesterday)
        sections.append(build_soccer_section(soccer_data, yesterday, today_str,
                                              firestore_results=soccer_fs if soccer_fs else None))
    else:
        print('[Email] soccer-today.json not found — skipping soccer section.')

    # MLB results — pull from Firestore using ET date to avoid UTC midnight mismatch
    mlb_fs_games = fetch_mlb_from_firestore(yesterday_et)
    if mlb_fs_games:
        mlb_html = build_mlb_section_firestore(mlb_fs_games, yesterday_et)
        if mlb_html:
            sections.append(mlb_html)
        # Build actuals dict for the tweet morning recap (yesterday W/L record)
        for g in mlb_fs_games:
            h_act = g.get('actualHomeScore')
            a_act = g.get('actualAwayScore')
            if h_act is not None and a_act is not None:
                mlb_actuals[(g.get('awayTeam', ''), g.get('homeTeam', ''))] = (a_act, h_act)
        mlb_picks_yest = mlb_fs_games  # expose for tweet draft morning recap
    else:
        # Fallback to archived file if Firestore unavailable
        print('[Email] Firestore returned no games — falling back to top-picks-yesterday.json')
        src = YESTERDAY_PICKS_PATH if os.path.exists(YESTERDAY_PICKS_PATH) else PICKS_PATH
        if os.path.exists(src):
            with open(src, encoding='utf-8') as f:
                mlb_picks_yest = json.load(f)
            mlb_actuals = fetch_mlb_actuals(yesterday_dt)
            mlb_html = build_mlb_section_with_actuals(mlb_picks_yest, yesterday_et, mlb_actuals)
            if mlb_html:
                sections.append(mlb_html)

    # Today's picks for tweet draft
    if os.path.exists(PICKS_PATH):
        with open(PICKS_PATH, encoding='utf-8') as f:
            mlb_picks_today = json.load(f)

    # NFL results (Firestore, past 2 days — Sun games appear in Tue email, MNF in Wed, TNF in Fri)
    two_days_ago   = (yesterday_dt - timedelta(days=1)).strftime('%Y-%m-%d')
    nfl_yest_games = fetch_nfl_from_firestore([yesterday, two_days_ago])
    if nfl_yest_games:
        nfl_results_html = build_nfl_results_section(nfl_yest_games)
        if nfl_results_html:
            sections.append(nfl_results_html)

    # NFL picks — only include games whose kickoff falls on today in ET
    if os.path.exists(NFL_PATH):
        with open(NFL_PATH, encoding='utf-8') as f:
            nfl_picks = [
                p for p in json.load(f)
                if _et_date(p.get('gameTime') or '') == today_et
            ]
        nfl_html = build_nfl_section(nfl_picks)
        if nfl_html:
            sections.append(nfl_html)

    # NCAAF results (Firestore) + upcoming picks (json)
    ncaaf_picks_list   = None
    ncaaf_yest_games   = []
    ncaaf_results_html = ''
    if os.path.exists(NCAAF_PATH):
        with open(NCAAF_PATH, encoding='utf-8') as f:
            ncaaf_picks_list = json.load(f)

    ncaaf_yest_games = fetch_ncaaf_from_firestore(yesterday)
    if ncaaf_yest_games:
        ncaaf_results_html = build_ncaaf_results_section(ncaaf_yest_games, yesterday)
        if ncaaf_results_html:
            sections.append(ncaaf_results_html)

    ncaaf_html = build_ncaaf_picks_section(ncaaf_picks_list or [])
    if ncaaf_html:
        sections.append(ncaaf_html)

    # NHL results (Firestore) + today's picks (json)
    if os.path.exists(NHL_PATH):
        with open(NHL_PATH, encoding='utf-8') as f:
            nhl_picks_list = json.load(f)
    else:
        nhl_picks_list = []

    nhl_yest_games = fetch_nhl_from_firestore(yesterday_et)
    if nhl_yest_games:
        nhl_results_html = build_nhl_results_section(nhl_yest_games, yesterday_et)
        if nhl_results_html:
            sections.append(nhl_results_html)

    nhl_picks_html = build_nhl_picks_section(nhl_picks_list, today_et)
    if nhl_picks_html:
        sections.append(nhl_picks_html)

    # NBA results (Firestore) + today's picks (json)
    nba_picks_list = []
    nba_yest_games = fetch_nba_from_firestore(yesterday_et)
    if os.path.exists(NBA_PATH):
        with open(NBA_PATH, encoding='utf-8') as f:
            nba_picks_list = json.load(f)
    nba_html = build_nba_section(nba_yest_games, nba_picks_list, yesterday_et, today_et)
    if nba_html:
        sections.append(nba_html)

    # NCAAM today's picks (json only — early season, no historical for email)
    ncaam_picks_list = []
    if os.path.exists(NCAAM_PATH):
        with open(NCAAM_PATH, encoding='utf-8') as f:
            ncaam_picks_list = json.load(f)
    ncaam_html = build_ncaam_picks_section(ncaam_picks_list, today_et)
    if ncaam_html:
        sections.append(ncaam_html)

    if not sections:
        print('[Email] No data available — skipping.')
        sys.exit(0)

    # Tweet drafts
    tweet_html = build_tweet_drafts(
        soccer_data, mlb_picks_today, mlb_actuals, nfl_picks,
        yesterday_et, today_str,
        mlb_yest_games=mlb_fs_games if mlb_fs_games else None,
        ncaaf_yest_games=ncaaf_yest_games if ncaaf_yest_games else None,
        ncaaf_picks=ncaaf_picks_list,
        nba_yest_games=nba_yest_games if nba_yest_games else None,
        nba_picks=nba_picks_list if nba_picks_list else None,
        ncaam_picks=ncaam_picks_list if ncaam_picks_list else None,
    )

    # Inline social card image if it was generated today
    social_card_html = ''
    card_path = os.path.join(ASSETS, 'social-picks.png')
    if os.path.exists(card_path):
        try:
            with open(card_path, 'rb') as cf:
                b64 = base64.b64encode(cf.read()).decode()
            social_card_html = f"""
    <h3 style="border-bottom:2px solid #1a1a2e;padding-bottom:6px;margin-top:32px">
      📱 Today's Social Card
    </h3>
    <p style="color:#555;font-size:13px;margin-top:0">Save and post to Instagram, Twitter, or TikTok.</p>
    <img src="data:image/png;base64,{b64}" style="max-width:100%;border-radius:12px" alt="Today's picks card">"""
        except Exception as exc:
            print(f'[Email] Could not inline social card: {exc}')

    body = '\n<br>\n'.join(sections)
    html = f"""<!DOCTYPE html>
<html>
<body style="font-family:Arial,sans-serif;max-width:700px;margin:auto;padding:20px;color:#222">
  <div style="background:#1a1a2e;color:white;padding:16px 20px;border-radius:8px 8px 0 0">
    <h2 style="margin:0">🏆 Jack's Models — Daily Report</h2>
    <p style="margin:4px 0 0;opacity:0.7;font-size:14px">{date_hdr}</p>
  </div>
  <div style="border:1px solid #ddd;border-top:none;padding:20px;border-radius:0 0 8px 8px">
    {body}
    {social_card_html}
    {tweet_html}
    <br>
    <p style="color:#aaa;font-size:12px;margin-top:24px">
      Generated automatically · Jack's Models
    </p>
  </div>
</body>
</html>"""

    subject = f"🏆 Jack's Models Daily Report — {today_et}"
    msg = MIMEMultipart('alternative')
    msg['Subject'] = subject
    msg['From']    = GMAIL_USER
    msg['To']      = EMAIL_TO
    msg.attach(MIMEText(html, 'html'))

    with smtplib.SMTP_SSL('smtp.gmail.com', 465) as smtp:
        smtp.login(GMAIL_USER, GMAIL_PASS)
        smtp.sendmail(GMAIL_USER, EMAIL_TO, msg.as_string())

    print(f'[Email] Sent "{subject}" to {EMAIL_TO}')


if __name__ == '__main__':
    main()
