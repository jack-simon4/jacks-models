"""
Fetch NCAA Men's Basketball efficiency stats from Barttorvik (T-Rank) and
write NCAAM-Stats.csv.

Source: https://barttorvik.com/2027_team_results.csv  (free, no auth required)

Column mapping written to CSV:
  Team     = team name (normalised to match NCAAM-Teams.csv)
  AdjO     = adjoe  (Adjusted Offensive Efficiency per 100 poss)
  AdjD     = adjde  (Adjusted Defensive Efficiency per 100 poss)
  AdjT     = adjt   (Adjusted Tempo, possessions per 40 min)
  Orank    = adjoe / league_avg_adjoe
  Drank    = adjde / league_avg_adjde
  Trank    = adjt  / league_avg_adjt
  HomeAdv  = 3.5   (standard NCAA home-court advantage in points)
"""

import csv
import io
import os
import re
import sys
import time
import requests
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from game_common import check_row_regression, update_freshness

ASSETS            = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'src', 'assets'))
OUTPUT            = os.path.join(ASSETS, 'NCAAM-Stats.csv')
BUCKET            = 'jesimon4-scoreboard.firebasestorage.app'
STORAGE_BLOB_NAME = 'NCAAM-Stats.csv'

# Season year (second year of the season, e.g. 2027 for 2026-27)
def season_year() -> int:
    now = datetime.now()
    return now.year + 1 if now.month >= 10 else now.year

HOME_ADV = 3.5

# Barttorvik name → our NCAAM-Teams.csv name
NAME_MAP = {
    'Cal St. Northridge':      'CSUN',
    'UMKC':                    'Kansas City',
    'McNeese St.':             'McNeese',
    'Nicholls St.':            'Nicholls',
    'SIU Edwardsville':        'SIUE',
    'Southeast Missouri St.':  'Southeast Missouri',
    'West Florida':            'Saint Francis',   # recent reclassification
    'St. Francis (BKN)':       'Saint Francis',
    'St. Francis (PA)':        'Saint Francis PA',
    "LIU":                     "Long Island University",
    'UTSA':                    'UT San Antonio',
    'UTRGV':                   'UT Rio Grande Valley',
    'UMass Lowell':            'Massachusetts-Lowell',
    'Col. of Charleston':      'College of Charleston',
    'N.C. A&T':                'NC A&T',
    'N.C. Central':            'NC Central',
    'UCSB':                    'UC Santa Barbara',
    'UCF':                     'Central Florida',
    'USF':                     'South Florida',
    'UIW':                     'Incarnate Word',
    'SIUE':                    'SIUE',
    'Loyola-Chicago':          'Loyola Chicago',
    'ETSU':                    'East Tennessee State',
    'SMU':                     'Southern Methodist',
    'BYU':                     'Brigham Young',
    'TCU':                     'Texas Christian',
    'LSU':                     'Louisiana State',
    'USC':                     'Southern California',
    'UNLV':                    'Nevada-Las Vegas',
    'UTEP':                    'Texas-El Paso',
    'UAB':                     'Alabama-Birmingham',
    'UConn':                   'Connecticut',
    'UMass':                   'Massachusetts',
    'UNC':                     'North Carolina',
    'UNI':                     'Northern Iowa',
    'UNCG':                    'UNC Greensboro',
    'UNCW':                    'UNC Wilmington',
    'UNC Asheville':           'UNC Asheville',
    'VCU':                     'Virginia Commonwealth',
}


HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
        'AppleWebKit/537.36 (KHTML, like Gecko) '
        'Chrome/120.0.0.0 Safari/537.36'
    ),
    'Accept':          'text/csv,text/plain,*/*',
    'Accept-Language': 'en-US,en;q=0.5',
    'Referer':         'https://barttorvik.com/',
    # Omit Accept-Encoding so the server sends plain text — requests does not
    # decompress brotli by default, so advertising "br" causes garbled output.
    'DNT':        '1',
    'Connection': 'keep-alive',
}


def _extract_title(html: str) -> str:
    m = re.search(r'<title[^>]*>(.*?)</title>', html, re.IGNORECASE | re.DOTALL)
    return m.group(1).strip() if m else ''


def _log_bad_response(r, url: str, attempt: int) -> None:
    ct    = r.headers.get('content-type', '—')
    srv   = r.headers.get('server', '—')
    cfray = r.headers.get('cf-ray', '—')
    loc   = r.headers.get('location', '—')
    body  = r.content.decode('utf-8', errors='replace')
    title = _extract_title(body)
    snip  = body.strip()[:300].replace('\n', ' ')
    print(
        f'[NCAAM Stats] Bad response: url={url} attempt={attempt}'
        f' status={r.status_code} content-type={ct}'
        + (f' title="{title}"' if title else '')
        + f'\n  body[:300]: {snip}'
        f'\n  server={srv} cf-ray={cfray} location={loc}'
    )


def fetch_csv(year: int) -> list[dict]:
    """Try Barttorvik URL patterns for the given season year.

    Note: do NOT visit the homepage first. barttorvik.com serves a Cloudflare
    JS challenge on the root domain which sets invalid cookies that then cause
    the data file requests to fail. Direct requests to /{year}_team_results.csv
    work without any prior cookie setup.
    """
    url = f'https://barttorvik.com/{year}_team_results.csv'
    for attempt in range(1, 4):   # 3 attempts max
        try:
            r = requests.get(url, headers=HEADERS, timeout=30)
            # Force UTF-8; requests defaults to ISO-8859-1 for text/* when no
            # charset header is present, which breaks multi-byte team names.
            text = r.content.decode('utf-8', errors='replace')
            if r.status_code == 200 and text.strip().startswith('rank'):
                rows = list(csv.DictReader(io.StringIO(text)))
                print(f'[NCAAM Stats] Downloaded {len(rows)} teams from {url}')
                return rows
            _log_bad_response(r, url, attempt)
        except Exception as exc:
            print(f'[NCAAM Stats] {url} attempt {attempt} failed: {exc}')
        if attempt < 3:
            time.sleep(5)
    return []


def _try_storage_fallback(output_path: str = None) -> bool:
    """Download NCAAM-Stats.csv from Firebase Storage as a fallback when Barttorvik fails.

    Uses the CSV only if it is newer than the existing local file (or if no local file exists).
    Returns True and writes output_path on success; False otherwise.
    Status written: 'fallback_storage'.
    """
    output_path = output_path or OUTPUT
    sa_json     = os.environ.get('FIREBASE_SERVICE_ACCOUNT', '')
    if not sa_json:
        print('[NCAAM Stats] FIREBASE_SERVICE_ACCOUNT not set — no storage fallback.')
        return False
    try:
        import json as _json
        import firebase_admin
        from firebase_admin import credentials, storage as fb_storage
    except ImportError:
        print('[NCAAM Stats] firebase-admin not installed — no storage fallback.')
        return False

    app = None
    try:
        app_name = '__ncaam_fallback__'
        try:
            cred = credentials.Certificate(_json.loads(sa_json))
            app  = firebase_admin.initialize_app(cred, {'storageBucket': BUCKET}, name=app_name)
        except ValueError:
            app = firebase_admin.get_app(app_name)
        bucket = fb_storage.bucket(app=app)
        blob   = bucket.blob(STORAGE_BLOB_NAME)
        blob.reload()
        storage_updated = blob.updated   # datetime | None
    except Exception as exc:
        print(f'[NCAAM Stats] Storage fallback init failed: {exc}')
        if app is not None:
            try:
                firebase_admin.delete_app(app)
            except Exception:
                pass
        return False

    # Skip if the local file is already newer than the storage blob
    if storage_updated and os.path.exists(output_path):
        local_mtime = datetime.fromtimestamp(os.path.getmtime(output_path), tz=timezone.utc)
        if local_mtime >= storage_updated:
            print('[NCAAM Stats] Local CSV is up-to-date — skipping storage fallback.')
            try:
                firebase_admin.delete_app(app)
            except Exception:
                pass
            return False

    try:
        content = blob.download_as_bytes()
    except Exception as exc:
        print(f'[NCAAM Stats] Storage fallback download failed: {exc}')
        try:
            firebase_admin.delete_app(app)
        except Exception:
            pass
        return False

    try:
        firebase_admin.delete_app(app)
    except Exception:
        pass

    text = content.decode('utf-8', errors='replace')
    if not text.strip().startswith('Team'):
        print('[NCAAM Stats] Storage blob does not look like NCAAM-Stats.csv — skipping fallback.')
        return False

    with open(output_path, 'wb') as f:
        f.write(content)
    rows = max(0, sum(1 for _ in text.splitlines()) - 1)
    update_freshness('ncaam_stats', rows, status='fallback_storage')
    print(f'[NCAAM Stats] Used storage fallback — {rows} teams.')
    return True


def main():
    year = season_year()
    print(f'[NCAAM Stats] Season year: {year}')

    rows = fetch_csv(year)
    if not rows:
        # Try Firebase Storage fallback before giving up
        if _try_storage_fallback():
            sys.exit(0)
        # Barttorvik blocks GitHub Actions IPs; keep the existing CSV rather than failing the workflow.
        if os.path.exists(OUTPUT):
            update_freshness('ncaam_stats', 0, status='stale_kept')
            print('::warning:: [NCAAM Stats] Fetch failed — keeping existing CSV (Barttorvik may be blocking).')
            sys.exit(0)
        print('[NCAAM Stats] No data and no existing CSV — aborting.')
        sys.exit(1)

    # Parse numeric values
    parsed = []
    for row in rows:
        try:
            parsed.append({
                'team': row['team'].strip(),
                'adjO': float(row['adjoe']),
                'adjD': float(row['adjde']),
                'adjT': float(row['adjt']),
            })
        except (ValueError, KeyError):
            continue

    if not parsed:
        print('[NCAAM Stats] No parseable rows — aborting.')
        sys.exit(1)

    # League averages (for rank ratios)
    avg_o = sum(p['adjO'] for p in parsed) / len(parsed)
    avg_d = sum(p['adjD'] for p in parsed) / len(parsed)
    avg_t = sum(p['adjT'] for p in parsed) / len(parsed)
    print(f'[NCAAM Stats] League avg: AdjO={avg_o:.1f}  AdjD={avg_d:.1f}  AdjT={avg_t:.1f}')

    fieldnames = ['Team', 'AdjO', 'AdjD', 'AdjT', 'Orank', 'Drank', 'Trank', 'HomeAdv']
    csv_rows = []
    skipped = []

    for p in parsed:
        name = NAME_MAP.get(p['team'], p['team'])
        csv_rows.append({
            'Team':    name,
            'AdjO':    round(p['adjO'], 6),
            'AdjD':    round(p['adjD'], 6),
            'AdjT':    round(p['adjT'], 6),
            'Orank':   round(p['adjO'] / avg_o, 9),
            'Drank':   round(p['adjD'] / avg_d, 9),
            'Trank':   round(p['adjT'] / avg_t, 9),
            'HomeAdv': HOME_ADV,
        })

    csv_rows.sort(key=lambda r: r['Team'])

    if not check_row_regression('ncaam_stats', len(csv_rows)):
        update_freshness('ncaam_stats', len(csv_rows), status='stale_kept')
        print('::warning:: [NCAAM Stats] Row-count regression — keeping existing CSV.')
        sys.exit(0)

    with open(OUTPUT, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(csv_rows)

    print(f'[NCAAM Stats] Wrote {len(csv_rows)} teams -> {OUTPUT}')
    update_freshness('ncaam_stats', len(csv_rows))


if __name__ == '__main__':
    main()
