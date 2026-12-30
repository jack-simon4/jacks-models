"""
Shared utilities for all scripts/*.py

- Team-name lookup maps (single source of truth for every sport)
- Firestore doc-ID helpers
- batch_get_docs() — chunked batch-read with 429 retry
- commit_with_retry() — batch commit with 429 retry
- derive_spread_edge() — model margin minus Vegas expected margin
- make_session() — requests.Session with User-Agent and retry adapter
"""

import json
import os
import tempfile
import time
from datetime import datetime, timezone

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ── NBA ───────────────────────────────────────────────────────────────────────
NBA_ABBREV_TO_NAME = {
    'ATL':  'Atlanta Hawks',          'BOS':  'Boston Celtics',
    'BKN':  'Brooklyn Nets',          'CHA':  'Charlotte Hornets',
    'CHI':  'Chicago Bulls',          'CLE':  'Cleveland Cavaliers',
    'DAL':  'Dallas Mavericks',       'DEN':  'Denver Nuggets',
    'DET':  'Detroit Pistons',        'GS':   'Golden State Warriors',   # ESPN uses GS
    'GSW':  'Golden State Warriors',  'HOU':  'Houston Rockets',
    'IND':  'Indiana Pacers',         'LAC':  'Los Angeles Clippers',
    'LAL':  'Los Angeles Lakers',     'MEM':  'Memphis Grizzlies',
    'MIA':  'Miami Heat',             'MIL':  'Milwaukee Bucks',
    'MIN':  'Minnesota Timberwolves', 'NO':   'New Orleans Pelicans',    # ESPN uses NO
    'NOP':  'New Orleans Pelicans',   'NY':   'New York Knicks',         # ESPN uses NY
    'NYK':  'New York Knicks',        'OKC':  'Oklahoma City Thunder',
    'ORL':  'Orlando Magic',          'PHI':  'Philadelphia 76ers',
    'PHX':  'Phoenix Suns',           'POR':  'Portland Trail Blazers',
    'SAC':  'Sacramento Kings',       'SA':   'San Antonio Spurs',       # ESPN uses SA
    'SAS':  'San Antonio Spurs',      'TOR':  'Toronto Raptors',
    'UTA':  'Utah Jazz',              'UTAH': 'Utah Jazz',               # ESPN uses UTAH
    'WAS':  'Washington Wizards',     'WSH':  'Washington Wizards',      # ESPN uses WSH
}

# ── NHL ───────────────────────────────────────────────────────────────────────
NHL_ABBREV_TO_NAME = {
    'ANA': 'Anaheim Ducks',          'BOS': 'Boston Bruins',
    'BUF': 'Buffalo Sabres',         'CGY': 'Calgary Flames',
    'CAR': 'Carolina Hurricanes',    'CHI': 'Chicago Blackhawks',
    'COL': 'Colorado Avalanche',     'CBJ': 'Columbus Blue Jackets',
    'DAL': 'Dallas Stars',           'DET': 'Detroit Red Wings',
    'EDM': 'Edmonton Oilers',        'FLA': 'Florida Panthers',
    'LAK': 'Los Angeles Kings',      'MIN': 'Minnesota Wild',
    'MTL': 'Montréal Canadiens',     'NSH': 'Nashville Predators',
    'NJD': 'New Jersey Devils',      'NYI': 'New York Islanders',
    'NYR': 'New York Rangers',       'OTT': 'Ottawa Senators',
    'PHI': 'Philadelphia Flyers',    'PIT': 'Pittsburgh Penguins',
    'SJS': 'San Jose Sharks',        'SEA': 'Seattle Kraken',
    'STL': 'St. Louis Blues',        'TBL': 'Tampa Bay Lightning',
    'TOR': 'Toronto Maple Leafs',    'UTA': 'Utah Mammoth',
    'VAN': 'Vancouver Canucks',      'VGK': 'Vegas Golden Knights',
    'WSH': 'Washington Capitals',    'WPG': 'Winnipeg Jets',
}

# ── NFL ───────────────────────────────────────────────────────────────────────
NFL_TEAM_NAMES = {
    'ARI': 'Arizona Cardinals',    'ATL': 'Atlanta Falcons',
    'BAL': 'Baltimore Ravens',     'BUF': 'Buffalo Bills',
    'CAR': 'Carolina Panthers',    'CHI': 'Chicago Bears',
    'CIN': 'Cincinnati Bengals',   'CLE': 'Cleveland Browns',
    'DAL': 'Dallas Cowboys',       'DEN': 'Denver Broncos',
    'DET': 'Detroit Lions',        'GB':  'Green Bay Packers',
    'HOU': 'Houston Texans',       'IND': 'Indianapolis Colts',
    'JAX': 'Jacksonville Jaguars', 'KC':  'Kansas City Chiefs',
    'LV':  'Las Vegas Raiders',    'LAC': 'Los Angeles Chargers',
    'LA':  'Los Angeles Rams',     'MIA': 'Miami Dolphins',
    'MIN': 'Minnesota Vikings',    'NE':  'New England Patriots',
    'NO':  'New Orleans Saints',   'NYG': 'New York Giants',
    'NYJ': 'New York Jets',        'PHI': 'Philadelphia Eagles',
    'PIT': 'Pittsburgh Steelers',  'SF':  'San Francisco 49ers',
    'SEA': 'Seattle Seahawks',     'TB':  'Tampa Bay Buccaneers',
    'TEN': 'Tennessee Titans',     'WAS': 'Washington Commanders',
}

NFL_ESPN_REMAP = {'WSH': 'WAS', 'JAC': 'JAX'}

# ── NCAAM ─────────────────────────────────────────────────────────────────────
# ESPN shortDisplayName → NCAAM-Stats.csv team name
NCAAM_ESPN_TO_CSV = {
    'Abilene Chrstn':   'Abilene Christian',
    'Alcorn St':        'Alcorn St.',
    'App State':        'Appalachian St.',
    'Arizona St':       'Arizona St.',
    'Arkansas St':      'Arkansas St.',
    'Ball State':       'Ball St.',
    'Bethune':          'Bethune Cookman',
    'Boston U':         'Boston University',
    'BYU':              'Brigham Young',
    'C Arkansas':       'Central Arkansas',
    'C Connecticut':    'Central Connecticut',
    'C Michigan':       'Central Michigan',
    'Charleston So':    'Charleston Southern',
    'Chicago St':       'Chicago St.',
    'Coastal':          'Coastal Carolina',
    'Colorado St':      'Colorado St.',
    'Delaware St':      'Delaware St.',
    'E Illinois':       'Eastern Illinois',
    'E Kentucky':       'Eastern Kentucky',
    'E Michigan':       'Eastern Michigan',
    'E Washington':     'Eastern Washington',
    'ETSU':             'East Tennessee St.',
    'FAU':              'Florida Atlantic',
    'FDU':              'Fairleigh Dickinson',
    'FGCU':             'Florida Gulf Coast',
    'Florida St':       'Florida St.',
    'Fresno St':        'Fresno St.',
    'G Washington':     'George Washington',
    'GA Southern':      'Georgia Southern',
    'Gardner-Webb':     'Gardner Webb',
    'Georgia St':       'Georgia St.',
    'Grambling':        'Grambling St.',
    "Hawai'i":          'Hawaii',
    'Idaho St':         'Idaho St.',
    'Illinois St':      'Illinois St.',
    'Indiana St':       'Indiana St.',
    'Iowa State':       'Iowa St.',
    'Jackson St':       'Jackson St.',
    'Jax State':        'Jacksonville St.',
    'Kennesaw St':      'Kennesaw St.',
    'Kent State':       'Kent St.',
    'Long Beach St':    'Long Beach St.',
    'Long Island':      'Long Island University',
    'MD Eastern':       'Maryland-Eastern Shore',
    'Miami':            'Miami FL',
    'Michigan St':      'Michigan St.',
    'Mississippi St':   'Mississippi St.',
    'Montana St':       'Montana St.',
    'Morehead St':      'Morehead St.',
    'Morgan St':        'Morgan St.',
    'Mount St Marys':   "Mount St. Mary's",
    'MTSU':             'Middle Tennessee',
    'Murray St':        'Murray St.',
    'N Colorado':       'Northern Colorado',
    'N Illinois':       'Northern Illinois',
    'N Kentucky':       'Northern Kentucky',
    'Norfolk St':       'Norfolk St.',
    'Ohio State':       'Ohio St.',
    'Oklahoma St':      'Oklahoma St.',
    'Omaha':            'Nebraska Omaha',
    'Oregon St':        'Oregon St.',
    'Penn State':       'Penn St.',
    'Pitt':             'Pittsburgh',
    'Prairie View':     'Prairie View A&M',
    'Sacramento St':    'Sacramento St.',
    'San Jose St':      'San Jose St.',
    'Santa Barbara':    'UC Santa Barbara',
    'SC Upstate':       'USC Upstate',
    'Seattle U':        'Seattle',
    'Tarleton St':      'Tarleton St.',
    'Tennessee St':     'Tennessee St.',
    'Texas A&M-CC':     'Texas A&M Corpus Chris',
    'Texas St':         'Texas St.',
    'UAB':              'Alabama-Birmingham',
    'USC':              'Southern California',
    'UT Rio Grande':    'UT Rio Grande Valley',
    'UTEP':             'Texas-El Paso',
    'UTSA':             'UT San Antonio',
    'Utah State':       'Utah St.',
    'Washington St':    'Washington St.',
    'Weber St':         'Weber St.',
    'Western KY':       'Western Kentucky',
    'Wright St':        'Wright St.',
    'Youngstown St':    'Youngstown St.',
}

# ── NCAAF ─────────────────────────────────────────────────────────────────────
# CFBD API team name → NCAAF-Stats.csv team name
NCAAF_CFBD_TO_CSV: dict[str, str] = {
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


# ── Doc-ID helpers ────────────────────────────────────────────────────────────

def _norm(name: str, strip_dot: bool = False) -> str:
    n = name.replace(' ', '_').replace("'", '')
    return n.replace('.', '') if strip_dot else n


def nba_doc_id(home: str, away: str, date_str: str) -> str:
    return f'nba_{_norm(home)}_{_norm(away)}_{date_str}'


def nfl_doc_id(home: str, away: str, date_str: str) -> str:
    return f'nfl_{_norm(home)}_{_norm(away)}_{date_str}'


def ncaam_doc_id(home: str, away: str, date_str: str) -> str:
    return f'ncaam_{_norm(home, True)}_{_norm(away, True)}_{date_str}'


def nhl_doc_id(game_id) -> str:
    return f'nhl_{game_id}'


def ncaaf_doc_id(game_id) -> str:
    return f'ncaaf_{game_id}'


# ── Firestore helpers ─────────────────────────────────────────────────────────

def batch_get_docs(db, doc_refs: list, label: str = 'batch', chunk_size: int = 25):
    """Batch-read Firestore documents in chunks with 429 retry.

    Returns (existing: dict[id -> snapshot], failed_ids: set[str]).
    Callers should skip doc_ids in failed_ids to avoid overwriting data
    that couldn't be verified.
    """
    existing: dict   = {}
    failed_ids: set  = set()
    for i in range(0, len(doc_refs), chunk_size):
        chunk   = doc_refs[i:i + chunk_size]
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
                    print(f'[{label}] 429 on batch read — retrying in {wait}s...')
                    time.sleep(wait)
                else:
                    print(f'[{label}] Batch read error: {exc}')
                    break
        if not success:
            for ref in chunk:
                failed_ids.add(ref.id)
        time.sleep(0.3)
    return existing, failed_ids


def commit_with_retry(batch, label: str = 'batch') -> None:
    """Commit a Firestore WriteBatch with retry on 429."""
    for attempt in range(1, 4):
        try:
            batch.commit()
            return
        except Exception as exc:
            if '429' in str(exc) and attempt < 3:
                wait = 10 * attempt
                print(f'[{label}] 429 on commit — retrying in {wait}s...')
                time.sleep(wait)
            else:
                raise


# ── Spread helpers ────────────────────────────────────────────────────────────

def derive_spread_edge(pred_home: float, pred_away: float, vegas_home) -> 'float | None':
    """Model's expected home margin minus Vegas's expected home margin.
    Positive = model likes the home team more than Vegas does."""
    if vegas_home is None:
        return None
    return round((pred_home - pred_away) - vegas_home, 1)


# ── HTTP session ──────────────────────────────────────────────────────────────

_FRESHNESS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data-freshness.json')


_SUCCESS_STATUSES = frozenset({'ok', 'approximated', 'fallback_storage', 'fallback_prior_season'})


def update_freshness(key: str, rows: int, status: str = 'ok', path: str = None) -> None:
    """Write a freshness record so pick scripts and dashboards can detect stale data.

    Schema:
      checkedAt     — timestamp of this run (always written)
      lastSuccessAt — timestamp of the last run that actually wrote fresh data
                      (only updated for success statuses; preserved otherwise)
      rows          — row count; for stale_kept with rows==0 the existing count
                      is preserved so staleness is visible
      status        — 'ok', 'stale_kept', 'partial', 'approximated', etc.

    Read-modify-write is atomic via tempfile + os.replace so two scripts updating
    different keys in sequence never clobber each other's data.
    """
    fp = path or _FRESHNESS_PATH
    try:
        with open(fp, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        data = {}

    now_str  = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    existing = data.get(key, {})

    # stale_kept with rows=0 means the caller didn't read the existing CSV's count;
    # preserve the last known count so staleness shows the real magnitude.
    if status == 'stale_kept' and rows == 0:
        rows = existing.get('rows', 0)

    entry: dict = {
        'checkedAt': now_str,
        'rows':      rows,
        'status':    status,
    }
    if status in _SUCCESS_STATUSES:
        entry['lastSuccessAt'] = now_str
    elif 'lastSuccessAt' in existing:
        entry['lastSuccessAt'] = existing['lastSuccessAt']

    data[key] = entry
    dir_ = os.path.dirname(os.path.abspath(fp))
    fd, tmp = tempfile.mkstemp(dir=dir_, suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as tf:
            json.dump(data, tf, indent=2)
        os.replace(tmp, fp)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def check_row_regression(key: str, new_rows: int, min_fraction: float = 0.5,
                         path: str = None) -> bool:
    """Return False (and print a warning) if new_rows dropped below min_fraction of
    the last known row count — indicating a likely fetch failure.  Returns True when
    there is no prior record (first run) or when the count looks healthy."""
    fp = path or _FRESHNESS_PATH
    try:
        with open(fp, 'r', encoding='utf-8') as f:
            data = json.load(f)
        last = data.get(key, {}).get('rows', 0)
        if last > 0 and new_rows < last * min_fraction:
            print(
                f'[Freshness] Row-count regression for {key}: '
                f'{new_rows} rows < {last * min_fraction:.0f} (50 % of {last}) '
                f'— keeping existing CSV.'
            )
            return False
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return True


def make_session() -> requests.Session:
    """Return a requests Session with User-Agent header and automatic retry on
    transient HTTP errors (429, 5xx), up to 4 total attempts."""
    s     = requests.Session()
    s.headers.update({'User-Agent': 'Mozilla/5.0 jacks-models/1.0'})
    retry = Retry(
        total=4,
        backoff_factor=0.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=['GET'],
        raise_on_status=False,
    )
    s.mount('https://', HTTPAdapter(max_retries=retry))
    s.mount('http://',  HTTPAdapter(max_retries=retry))
    return s
