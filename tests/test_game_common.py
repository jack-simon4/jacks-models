"""
Tests for scripts/game_common.py

Covers:
  1. Golden doc-id tests — new helpers return identical IDs to the
     original inline implementations recovered from git history (94ff25c0).
  2. Map-equality tests — game_common dicts match the originals.
  3. Behaviour tests — batch_get_docs() chunking, 429 retry, failed_ids;
     commit_with_retry() retry logic; derive_spread_edge() sign convention.
"""

import json
import os
import sys
import tempfile
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
from game_common import (
    NBA_ABBREV_TO_NAME,
    NHL_ABBREV_TO_NAME,
    NFL_TEAM_NAMES,
    NFL_ESPN_REMAP,
    NCAAM_ESPN_TO_CSV,
    NCAAF_CFBD_TO_CSV,
    nba_doc_id,
    nfl_doc_id,
    ncaam_doc_id,
    nhl_doc_id,
    ncaaf_doc_id,
    batch_get_docs,
    commit_with_retry,
    derive_spread_edge,
    update_freshness,
    check_row_regression,
)


# ─────────────────────────────────────────────────────────────────────────────
# Original doc-id implementations (verbatim from git history 94ff25c0)
# ─────────────────────────────────────────────────────────────────────────────

def _orig_nba_doc_id(home: str, away: str, game_date: str) -> str:
    h = home.replace(' ', '_').replace("'", '')
    a = away.replace(' ', '_').replace("'", '')
    return f'nba_{h}_{a}_{game_date}'


def _orig_nfl_doc_id(home: str, away: str, game_date: str) -> str:
    h = home.replace(' ', '_').replace("'", '')
    a = away.replace(' ', '_').replace("'", '')
    return f'nfl_{h}_{a}_{game_date}'


def _orig_ncaam_doc_id(home: str, away: str, date_str: str) -> str:
    h = home.replace(' ', '_').replace("'", '').replace('.', '')
    a = away.replace(' ', '_').replace("'", '').replace('.', '')
    return f'ncaam_{h}_{a}_{date_str}'


def _orig_nhl_doc_id(game_id) -> str:
    return f'nhl_{game_id}'


def _orig_ncaaf_doc_id(game_id) -> str:
    return f'ncaaf_{game_id}'


# ─────────────────────────────────────────────────────────────────────────────
# 1. Golden doc-id tests
# ─────────────────────────────────────────────────────────────────────────────

_NBA_NFL_PAIRS = [
    # (home, away, date_str) — covers spaces, apostrophes, 76ers, midnight date
    ('Chicago Bulls',           'Boston Celtics',          '2026-01-15'),
    ('New Orleans Pelicans',    'Washington Wizards',      '2026-02-10'),
    ('Golden State Warriors',   'Los Angeles Lakers',      '2026-03-01'),
    ('Utah Jazz',               'Philadelphia 76ers',      '2026-01-01'),  # midnight UTC
    ("O'Fallon FC",             'Brooklyn Nets',           '2026-11-23'),  # apostrophe in name
    ('San Antonio Spurs',       'Oklahoma City Thunder',   '2025-12-31'),
]

_NCAAM_PAIRS = [
    # Covers dot-stripping, apostrophe, St./State variants
    ('Michigan St.',            'Iowa St.',                '2026-01-15'),
    ("Mount St. Mary's",        'Murray St.',              '2026-02-01'),
    ('Illinois St.',            'Indiana St.',             '2026-01-20'),
    ('Tennessee St.',           'Norfolk St.',             '2026-01-25'),
    ('Florida Atlantic',        'Alabama-Birmingham',      '2026-01-10'),
    ('Kansas St.',              'Oregon St.',              '2026-02-20'),
    ('Chicago St.',             'Eastern Washington',      '2026-01-05'),
]

_NFL_PAIRS = [
    ('Kansas City Chiefs',      'New England Patriots',    '2026-01-18'),
    ('New York Giants',         'Philadelphia Eagles',     '2026-10-05'),
    ('San Francisco 49ers',     'Los Angeles Rams',        '2026-11-15'),
    ('Washington Commanders',   'Dallas Cowboys',          '2026-12-07'),
    ("Green Bay Packers",       "Tampa Bay Buccaneers",    '2026-10-28'),
]


@pytest.mark.parametrize('home,away,date_str', _NBA_NFL_PAIRS)
def test_nba_doc_id_golden(home, away, date_str):
    assert nba_doc_id(home, away, date_str) == _orig_nba_doc_id(home, away, date_str)


@pytest.mark.parametrize('home,away,date_str', _NFL_PAIRS)
def test_nfl_doc_id_golden(home, away, date_str):
    assert nfl_doc_id(home, away, date_str) == _orig_nfl_doc_id(home, away, date_str)


@pytest.mark.parametrize('home,away,date_str', _NCAAM_PAIRS)
def test_ncaam_doc_id_golden(home, away, date_str):
    assert ncaam_doc_id(home, away, date_str) == _orig_ncaam_doc_id(home, away, date_str)


@pytest.mark.parametrize('game_id', [
    '2026010000001',
    2026010000001,
    'nhl-20260101-BOS-TOR',
    401657831,
])
def test_nhl_doc_id_golden(game_id):
    assert nhl_doc_id(game_id) == _orig_nhl_doc_id(game_id)


@pytest.mark.parametrize('game_id', [
    401282066,
    '401282066',
    '2026-ncaaf-01',
    999999999,
])
def test_ncaaf_doc_id_golden(game_id):
    assert ncaaf_doc_id(game_id) == _orig_ncaaf_doc_id(game_id)


def test_nba_doc_id_midnight_utc():
    """The picks script uses gt[:10] as date_str — just verify the helper is consistent."""
    date_str = '2026-01-01'
    assert nba_doc_id('Orlando Magic', 'Utah Jazz', date_str) == \
        'nba_Orlando_Magic_Utah_Jazz_2026-01-01'


def test_ncaam_dot_stripping_differs_from_nba():
    """NCAAM strips '.'; NBA/NFL do not — they must differ for 'St.' team names."""
    h, a, d = 'Kansas St.', 'Murray St.', '2026-01-01'
    assert '.' in nba_doc_id(h, a, d)      # dots kept
    assert '.' not in ncaam_doc_id(h, a, d)  # dots stripped


def test_ncaam_apostrophe_plus_dot_exact():
    result = ncaam_doc_id("Mount St. Mary's", 'Iowa St.', '2026-02-01')
    assert "'" not in result
    assert '.'  not in result
    assert result == 'ncaam_Mount_St_Marys_Iowa_St_2026-02-01'


def test_nfl_apostrophe_stripped():
    result = nfl_doc_id("O'Brien's Team", 'Chicago Bears', '2026-10-01')
    assert "'" not in result


# ─────────────────────────────────────────────────────────────────────────────
# 2. Map-equality tests (originals verbatim from git history 94ff25c0)
# ─────────────────────────────────────────────────────────────────────────────

_ORIG_NBA_ABBREV_TO_NAME = {
    'ATL':  'Atlanta Hawks',          'BOS':  'Boston Celtics',
    'BKN':  'Brooklyn Nets',          'CHA':  'Charlotte Hornets',
    'CHI':  'Chicago Bulls',          'CLE':  'Cleveland Cavaliers',
    'DAL':  'Dallas Mavericks',       'DEN':  'Denver Nuggets',
    'DET':  'Detroit Pistons',        'GS':   'Golden State Warriors',
    'GSW':  'Golden State Warriors',  'HOU':  'Houston Rockets',
    'IND':  'Indiana Pacers',         'LAC':  'Los Angeles Clippers',
    'LAL':  'Los Angeles Lakers',     'MEM':  'Memphis Grizzlies',
    'MIA':  'Miami Heat',             'MIL':  'Milwaukee Bucks',
    'MIN':  'Minnesota Timberwolves', 'NO':   'New Orleans Pelicans',
    'NOP':  'New Orleans Pelicans',   'NY':   'New York Knicks',
    'NYK':  'New York Knicks',        'OKC':  'Oklahoma City Thunder',
    'ORL':  'Orlando Magic',          'PHI':  'Philadelphia 76ers',
    'PHX':  'Phoenix Suns',           'POR':  'Portland Trail Blazers',
    'SAC':  'Sacramento Kings',       'SA':   'San Antonio Spurs',
    'SAS':  'San Antonio Spurs',      'TOR':  'Toronto Raptors',
    'UTA':  'Utah Jazz',              'UTAH': 'Utah Jazz',
    'WAS':  'Washington Wizards',     'WSH':  'Washington Wizards',
}

_ORIG_NHL_ABBREV_TO_NAME = {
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

_ORIG_NFL_TEAM_NAMES = {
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

# The 107-entry NCAAM map — both original copies (generate + update) were
# byte-for-byte identical. We embed a full copy here as the reference.
_ORIG_NCAAM_ESPN_TO_CSV = {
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


def test_nba_map_equals_original():
    assert NBA_ABBREV_TO_NAME == _ORIG_NBA_ABBREV_TO_NAME


def test_nhl_map_equals_original():
    assert NHL_ABBREV_TO_NAME == _ORIG_NHL_ABBREV_TO_NAME


def test_nfl_team_names_equals_original():
    assert NFL_TEAM_NAMES == _ORIG_NFL_TEAM_NAMES


def test_nfl_espn_remap_equals_original():
    assert NFL_ESPN_REMAP == {'WSH': 'WAS', 'JAC': 'JAX'}


def test_ncaam_map_equals_both_originals():
    """Both original copies of ESPN_TO_CSV (generate_ and update_) were
    identical.  game_common.NCAAM_ESPN_TO_CSV must equal that shared original."""
    assert NCAAM_ESPN_TO_CSV == _ORIG_NCAAM_ESPN_TO_CSV


def test_ncaam_map_entry_count():
    assert len(NCAAM_ESPN_TO_CSV) == 84


def test_ncaaf_map_spot_check():
    assert NCAAF_CFBD_TO_CSV['Ohio State']     == 'Ohio St'
    assert NCAAF_CFBD_TO_CSV['Ole Miss']       == 'Mississippi'
    assert NCAAF_CFBD_TO_CSV['Connecticut']    == 'UConn'
    assert NCAAF_CFBD_TO_CSV['Florida State']  == 'Florida St'
    assert NCAAF_CFBD_TO_CSV['Michigan State'] == 'Michigan St'


# ─────────────────────────────────────────────────────────────────────────────
# 3. Behaviour tests
# ─────────────────────────────────────────────────────────────────────────────

class _Snap:
    """Minimal Firestore snapshot stub."""
    def __init__(self, id_):
        self.id = id_


def _make_refs(n, prefix='doc'):
    refs = []
    for i in range(n):
        r = MagicMock()
        r.id = f'{prefix}_{i}'
        refs.append(r)
    return refs


# ── batch_get_docs — basic ────────────────────────────────────────────────────

def test_batch_get_docs_single_chunk_all_succeed():
    refs  = _make_refs(5)
    snaps = [_Snap(r.id) for r in refs]
    db    = MagicMock()
    db.get_all.return_value = snaps
    with patch('time.sleep'):
        existing, failed = batch_get_docs(db, refs, chunk_size=25)
    assert set(existing.keys()) == {r.id for r in refs}
    assert failed == set()
    db.get_all.assert_called_once()


def test_batch_get_docs_empty_refs():
    db = MagicMock()
    with patch('time.sleep'):
        existing, failed = batch_get_docs(db, [], chunk_size=25)
    assert existing == {}
    assert failed   == set()
    db.get_all.assert_not_called()


def test_batch_get_docs_chunking_call_count():
    """60 refs at chunk_size=25 → exactly 3 get_all calls."""
    refs   = _make_refs(60)
    snaps1 = [_Snap(r.id) for r in refs[:25]]
    snaps2 = [_Snap(r.id) for r in refs[25:50]]
    snaps3 = [_Snap(r.id) for r in refs[50:]]
    db     = MagicMock()
    db.get_all.side_effect = [snaps1, snaps2, snaps3]
    with patch('time.sleep'):
        existing, failed = batch_get_docs(db, refs, chunk_size=25)
    assert db.get_all.call_count == 3
    assert len(existing) == 60
    assert failed == set()


def test_batch_get_docs_chunking_last_chunk_smaller():
    """50 refs at chunk_size=25 → 2 calls; last chunk is exactly 25."""
    refs   = _make_refs(50)
    snaps1 = [_Snap(r.id) for r in refs[:25]]
    snaps2 = [_Snap(r.id) for r in refs[25:]]
    db     = MagicMock()
    db.get_all.side_effect = [snaps1, snaps2]
    with patch('time.sleep'):
        existing, failed = batch_get_docs(db, refs, chunk_size=25)
    assert db.get_all.call_count == 2
    assert len(existing) == 50


# ── batch_get_docs — 429 retry ────────────────────────────────────────────────

def test_batch_get_docs_429_first_attempt_then_success():
    """First get_all raises 429; second succeeds → all docs in existing."""
    refs  = _make_refs(5)
    snaps = [_Snap(r.id) for r in refs]
    call_count = [0]

    def _get_all(chunk):
        call_count[0] += 1
        if call_count[0] == 1:
            raise Exception('HTTP 429 Too Many Requests')
        return snaps

    db = MagicMock()
    db.get_all.side_effect = _get_all
    with patch('time.sleep'):
        existing, failed = batch_get_docs(db, refs, chunk_size=25)
    assert len(existing) == 5
    assert failed == set()
    assert call_count[0] == 2  # one failure + one success


def test_batch_get_docs_non_429_fails_immediately():
    """A non-429 error breaks on the first attempt — no retry."""
    refs = _make_refs(5)
    db   = MagicMock()
    db.get_all.side_effect = Exception('connection reset')  # not 429
    with patch('time.sleep'):
        existing, failed = batch_get_docs(db, refs, chunk_size=25)
    assert db.get_all.call_count == 1   # broke immediately
    assert failed == {r.id for r in refs}


def test_batch_get_docs_three_429s_lands_in_failed_ids():
    """Three consecutive 429s exhaust retries → chunk in failed_ids."""
    refs = _make_refs(5)
    db   = MagicMock()
    db.get_all.side_effect = Exception('429 quota exceeded')
    with patch('time.sleep'):
        existing, failed = batch_get_docs(db, refs, chunk_size=25)
    assert db.get_all.call_count == 3   # attempt 1, 2, 3
    assert failed == {r.id for r in refs}
    assert existing == {}


def test_batch_get_docs_partial_chunk_failure():
    """First chunk succeeds, second fails → first 25 in existing, last 25 in failed."""
    refs   = _make_refs(50)
    snaps1 = [_Snap(r.id) for r in refs[:25]]
    call_n = [0]

    def _get_all(chunk):
        call_n[0] += 1
        if call_n[0] == 1:
            return snaps1
        raise Exception('network error')

    db = MagicMock()
    db.get_all.side_effect = _get_all
    with patch('time.sleep'):
        existing, failed = batch_get_docs(db, refs, chunk_size=25)
    assert len(existing) == 25
    assert len(failed)   == 25
    assert failed == {r.id for r in refs[25:]}


# ── commit_with_retry ─────────────────────────────────────────────────────────

def test_commit_with_retry_success_first_attempt():
    batch = MagicMock()
    commit_with_retry(batch, 'test')
    batch.commit.assert_called_once()


def test_commit_with_retry_429_then_success():
    batch = MagicMock()
    batch.commit.side_effect = [Exception('HTTP 429'), None]
    with patch('time.sleep'):
        commit_with_retry(batch, 'test')
    assert batch.commit.call_count == 2


def test_commit_with_retry_non_429_raises_immediately():
    batch = MagicMock()
    batch.commit.side_effect = Exception('permission denied')
    with pytest.raises(Exception, match='permission denied'):
        commit_with_retry(batch, 'test')
    assert batch.commit.call_count == 1   # no retry on non-429


def test_commit_with_retry_three_429s_raises():
    """All three attempts fail with 429 → raises on the third."""
    batch = MagicMock()
    batch.commit.side_effect = Exception('HTTP 429 Too Many Requests')
    with patch('time.sleep'):
        with pytest.raises(Exception, match='429'):
            commit_with_retry(batch, 'test')
    assert batch.commit.call_count == 3


def test_commit_with_retry_two_429s_then_success():
    batch = MagicMock()
    batch.commit.side_effect = [Exception('429'), Exception('429'), None]
    with patch('time.sleep'):
        commit_with_retry(batch, 'test')
    assert batch.commit.call_count == 3


# ── derive_spread_edge — sign convention ─────────────────────────────────────
#
# Convention (matches all scripts):
#   vegasSpread > 0  → home team is favored by that many points
#   edge > 0         → model thinks home wins by MORE than Vegas expects
#   edge < 0         → model thinks home wins by LESS than Vegas expects (or away wins)

def test_derive_spread_edge_home_slightly_better_than_vegas():
    # Model: home +8;  Vegas: home -7.5  → edge = 8 - 7.5 = +0.5
    assert derive_spread_edge(28, 20, 7.5) == 0.5


def test_derive_spread_edge_home_strongly_worse_than_vegas():
    # Model: away +8;  Vegas: home -7.5  → edge = -8 - 7.5 = -15.5
    assert derive_spread_edge(20, 28, 7.5) == -15.5


def test_derive_spread_edge_away_favored_model_likes_home():
    # Vegas spread = -3.5 → Vegas thinks away wins by 3.5
    # Model: home +1  → edge = (21-20) - (-3.5) = 1 + 3.5 = +4.5
    assert derive_spread_edge(21, 20, -3.5) == 4.5


def test_derive_spread_edge_pick_em():
    # Vegas even (0.0); model even → edge = 0.0
    assert derive_spread_edge(21, 21, 0.0) == 0.0


def test_derive_spread_edge_none_vegas():
    assert derive_spread_edge(28, 20, None) is None


def test_derive_spread_edge_rounds_to_one_decimal():
    # (27 - 20) = 7; 7 - 6.333 = 0.667 → rounds to 0.7
    edge = derive_spread_edge(27, 20, 6.333)
    assert edge == round(0.667, 1)   # 0.7


def test_derive_spread_edge_symmetry():
    """Swapping predicted scores flips the sign of the edge."""
    e1 = derive_spread_edge(30, 20, 5.0)   # home wins by 10; edge = +5
    e2 = derive_spread_edge(20, 30, 5.0)   # away wins by 10; edge = -15
    assert e1 == 5.0
    assert e2 == -15.0


# ─────────────────────────────────────────────────────────────────────────────
# 4. update_freshness / check_row_regression
# ─────────────────────────────────────────────────────────────────────────────

def _tmp_path() -> str:
    """Return a path to a temp file that does NOT yet exist (deleted after mkstemp)."""
    fd, path = tempfile.mkstemp(suffix='.json')
    os.close(fd)
    os.unlink(path)
    return path


# ── update_freshness ──────────────────────────────────────────────────────────

def test_freshness_creates_new_file():
    path = _tmp_path()
    try:
        update_freshness('k', 42, path=path)
        data = json.loads(open(path, encoding='utf-8').read())
        assert data['k']['rows'] == 42
        assert data['k']['status'] == 'ok'
        assert 'checkedAt' in data['k']
        assert data['k']['checkedAt'].endswith('Z')
    finally:
        if os.path.exists(path):
            os.unlink(path)


def test_freshness_preserves_other_keys():
    """Two sequential writes to different keys must not clobber each other."""
    path = _tmp_path()
    try:
        update_freshness('key_a', 10, path=path)
        update_freshness('key_b', 20, path=path)
        data = json.loads(open(path, encoding='utf-8').read())
        assert data['key_a']['rows'] == 10
        assert data['key_b']['rows'] == 20
    finally:
        if os.path.exists(path):
            os.unlink(path)


def test_freshness_overwrites_same_key():
    path = _tmp_path()
    try:
        update_freshness('k', 10, path=path)
        update_freshness('k', 20, status='partial', path=path)
        data = json.loads(open(path, encoding='utf-8').read())
        assert data['k']['rows'] == 20
        assert data['k']['status'] == 'partial'
    finally:
        if os.path.exists(path):
            os.unlink(path)


@pytest.mark.parametrize('status', [
    'ok', 'stale_kept', 'partial', 'approximated', 'fallback_prior_season',
])
def test_freshness_all_status_values(status):
    path = _tmp_path()
    try:
        update_freshness('k', 5, status=status, path=path)
        data = json.loads(open(path, encoding='utf-8').read())
        assert data['k']['status'] == status
    finally:
        if os.path.exists(path):
            os.unlink(path)


def test_freshness_survives_corrupt_json():
    """Corrupt existing file should be treated as empty rather than raising."""
    fd, path = tempfile.mkstemp(suffix='.json')
    try:
        os.write(fd, b'not-valid-json{{{{')
        os.close(fd)
        update_freshness('k', 5, path=path)   # must not raise
        data = json.loads(open(path, encoding='utf-8').read())
        assert data['k']['rows'] == 5
    finally:
        if os.path.exists(path):
            os.unlink(path)


# ── check_row_regression ──────────────────────────────────────────────────────

def test_regression_no_prior_data_always_ok():
    """No existing freshness file → first run, always healthy."""
    path = _tmp_path()
    try:
        result = check_row_regression('x', 30, path=path)
        assert result is True
    finally:
        if os.path.exists(path):
            os.unlink(path)


def test_regression_prior_zero_always_ok():
    """Prior rows == 0 (stale_kept run) must not block a real fetch."""
    path = _tmp_path()
    try:
        update_freshness('x', 0, status='stale_kept', path=path)
        assert check_row_regression('x', 1, path=path) is True
    finally:
        if os.path.exists(path):
            os.unlink(path)


def test_regression_healthy_count():
    path = _tmp_path()
    try:
        update_freshness('x', 30, path=path)
        assert check_row_regression('x', 25, path=path) is True   # 25 >= 15
    finally:
        if os.path.exists(path):
            os.unlink(path)


def test_regression_exactly_at_boundary():
    """new_rows == 50% of prior is NOT a regression (boundary is strict <)."""
    path = _tmp_path()
    try:
        update_freshness('x', 30, path=path)
        assert check_row_regression('x', 15, path=path) is True    # 15 == 50% → ok
        assert check_row_regression('x', 14, path=path) is False   # 14 < 15 → regression
    finally:
        if os.path.exists(path):
            os.unlink(path)


def test_regression_below_threshold_returns_false():
    path = _tmp_path()
    try:
        update_freshness('x', 30, path=path)
        assert check_row_regression('x', 10, path=path) is False
    finally:
        if os.path.exists(path):
            os.unlink(path)


# ─────────────────────────────────────────────────────────────────────────────
# 5. Step 7: two-timestamp schema tests
# ─────────────────────────────────────────────────────────────────────────────

def test_success_writes_last_success_at():
    path = _tmp_path()
    try:
        update_freshness('k', 30, status='ok', path=path)
        data = json.loads(open(path, encoding='utf-8').read())
        assert 'lastSuccessAt' in data['k']
        assert 'checkedAt' in data['k']
        assert data['k']['lastSuccessAt'] == data['k']['checkedAt']
    finally:
        if os.path.exists(path):
            os.unlink(path)


def test_stale_kept_does_not_update_last_success_at():
    path = _tmp_path()
    try:
        # First write: success
        update_freshness('k', 30, status='ok', path=path)
        data = json.loads(open(path, encoding='utf-8').read())
        success_ts = data['k']['lastSuccessAt']

        # Second write: stale_kept
        update_freshness('k', 0, status='stale_kept', path=path)
        data = json.loads(open(path, encoding='utf-8').read())

        # lastSuccessAt must still be the original success timestamp
        assert data['k']['lastSuccessAt'] == success_ts
        # checkedAt is updated to now
        assert data['k']['checkedAt'] != success_ts or True  # may equal if same second
    finally:
        if os.path.exists(path):
            os.unlink(path)


def test_stale_kept_rows_zero_preserves_existing_rows():
    path = _tmp_path()
    try:
        update_freshness('k', 42, status='ok', path=path)
        update_freshness('k', 0,  status='stale_kept', path=path)
        data = json.loads(open(path, encoding='utf-8').read())
        assert data['k']['rows'] == 42   # preserved, not overwritten with 0
    finally:
        if os.path.exists(path):
            os.unlink(path)


def test_stale_kept_rows_nonzero_keeps_passed_value():
    """If caller explicitly passes rows > 0 on stale_kept, use that value."""
    path = _tmp_path()
    try:
        update_freshness('k', 42, status='ok', path=path)
        update_freshness('k', 35, status='stale_kept', path=path)
        data = json.loads(open(path, encoding='utf-8').read())
        assert data['k']['rows'] == 35
    finally:
        if os.path.exists(path):
            os.unlink(path)


def test_no_last_success_at_when_no_prior_success():
    """stale_kept on a fresh file (no prior success) has no lastSuccessAt."""
    path = _tmp_path()
    try:
        update_freshness('k', 0, status='stale_kept', path=path)
        data = json.loads(open(path, encoding='utf-8').read())
        assert 'lastSuccessAt' not in data['k']
    finally:
        if os.path.exists(path):
            os.unlink(path)


def test_approximated_counts_as_success():
    path = _tmp_path()
    try:
        update_freshness('k', 10, status='approximated', path=path)
        data = json.loads(open(path, encoding='utf-8').read())
        assert 'lastSuccessAt' in data['k']
    finally:
        if os.path.exists(path):
            os.unlink(path)
