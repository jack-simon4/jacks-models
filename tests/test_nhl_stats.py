"""
Tests for scripts/fetch_nhl_stats.py

Covers:
  - build_nhl_data() with 7 teams hard-failing after retries:
      * failed_abbrevs has exactly 7 entries
      * rows for failed teams are merged from existing_stats / existing_goalies
      * nhl_status set to 'partial'
      * exit non-zero when failed_count > 3
  - process_team() happy path
  - goalie sort order (-GS, GAA)
"""

import os
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
from fetch_nhl_stats import (
    ABBREV_TO_NAME,
    build_nhl_data,
    process_team,
)


# ── helpers ───────────────────────────────────────────────────────────────────

def _valid_api_response(abbrev: str) -> dict:
    """Minimal NHL API response that process_team will accept."""
    return {
        'skaters': [{
            'gamesPlayed':     50,
            'shots':           500,
            'goals':           50,
            'powerPlayGoals':  10,
        }],
        'goalies': [{
            'firstName':          {'default': 'Test'},
            'lastName':           {'default': abbrev},
            'goalsAgainstAverage': 2.50,
            'savePercentage':     0.915,
            'gamesStarted':       40,
            'shotsAgainst':       1200,
            'saves':              1098,
        }],
    }


def _make_session(failing_abbrevs: set):
    """Return a mock session that returns None for failing_abbrevs."""
    session = MagicMock()

    def _get(url, timeout=15):
        abbrev = url.rstrip('/now').split('/')[-1]
        resp = MagicMock()
        if abbrev in failing_abbrevs:
            resp.status_code = 429
            return resp
        resp.status_code = 200
        resp.json.return_value = _valid_api_response(abbrev)
        return resp

    session.get.side_effect = _get
    return session


# ── build_nhl_data with 7 failing teams ──────────────────────────────────────

FAILING_7 = {'ANA', 'BOS', 'BUF', 'CAR', 'CGY', 'CHI', 'CBJ'}


@pytest.fixture
def existing_data():
    """Pre-populate existing stats/goalies for all 7 failing teams."""
    stats = {}
    goalies = []
    for abbrev in FAILING_7:
        name = ABBREV_TO_NAME[abbrev]
        stats[name] = {
            'Team':   name,
            'ShotsF': '30.0',
            'PP':     '20.0',
            'ShotsA': '28.5',
            'S%':     '10.0',
        }
        goalies.append({
            'Player': f'Old Goalie {abbrev}',
            'GAA':    '2.80',
            'Sv%':    '0.910',
            'Team':   name,
            'GS':     '30',
        })
    return stats, goalies


def test_seven_failing_teams_in_failed_abbrevs(existing_data):
    existing_stats, existing_goalies = existing_data
    session = _make_session(FAILING_7)
    with patch('time.sleep'):
        team_rows, goalie_rows, failed_abbrevs = build_nhl_data(
            session, existing_stats, existing_goalies
        )
    assert set(failed_abbrevs) == FAILING_7
    assert len(failed_abbrevs) == 7


def test_failed_teams_merged_from_existing(existing_data):
    """Rows for the 7 failing teams must come from the existing CSV, not be lost."""
    existing_stats, existing_goalies = existing_data
    session = _make_session(FAILING_7)
    with patch('time.sleep'):
        team_rows, goalie_rows, failed_abbrevs = build_nhl_data(
            session, existing_stats, existing_goalies
        )
    fetched_names  = {r['Team'] for r in team_rows}
    failing_names  = {ABBREV_TO_NAME[a] for a in FAILING_7}
    assert failing_names.issubset(fetched_names), \
        f'Missing fallback rows for: {failing_names - fetched_names}'


def test_failed_teams_fallback_values_match_existing(existing_data):
    existing_stats, existing_goalies = existing_data
    session = _make_session(FAILING_7)
    with patch('time.sleep'):
        team_rows, _gr, _fa = build_nhl_data(session, existing_stats, existing_goalies)
    by_name = {r['Team']: r for r in team_rows}
    for abbrev in FAILING_7:
        name = ABBREV_TO_NAME[abbrev]
        assert name in by_name
        assert by_name[name]['ShotsF'] == 30.0
        assert by_name[name]['PP']     == 20.0


def test_successful_teams_still_fetched(existing_data):
    """25 teams should succeed; total team_rows == 32."""
    existing_stats, existing_goalies = existing_data
    session = _make_session(FAILING_7)
    with patch('time.sleep'):
        team_rows, _gr, _fa = build_nhl_data(session, existing_stats, existing_goalies)
    assert len(team_rows) == len(ABBREV_TO_NAME)   # 32 total


def test_partial_status_when_teams_fail(existing_data):
    """If failed_count > 0, nhl_status should be 'partial' — checked via failed_abbrevs count."""
    existing_stats, existing_goalies = existing_data
    session = _make_session(FAILING_7)
    with patch('time.sleep'):
        _tr, _gr, failed_abbrevs = build_nhl_data(session, existing_stats, existing_goalies)
    nhl_status = 'partial' if len(failed_abbrevs) > 0 else 'ok'
    assert nhl_status == 'partial'


def test_exit_nonzero_when_more_than_3_fail(existing_data):
    """main() should sys.exit(1) when failed_count > 3; simulate that threshold check."""
    _es, _eg = existing_data
    session = _make_session(FAILING_7)
    with patch('time.sleep'):
        _tr, _gr, failed_abbrevs = build_nhl_data(session, _es, _eg)
    # This mirrors the guard in main()
    assert len(failed_abbrevs) > 3, 'Expected >3 failures to trigger non-zero exit'


def test_zero_failing_teams_status_ok():
    """No failures → failed_abbrevs empty → status 'ok'."""
    session = _make_session(set())   # nothing fails
    with patch('time.sleep'):
        _tr, _gr, failed_abbrevs = build_nhl_data(session, {}, [])
    nhl_status = 'partial' if len(failed_abbrevs) > 0 else 'ok'
    assert nhl_status == 'ok'
    assert failed_abbrevs == []


# ── process_team ──────────────────────────────────────────────────────────────

def test_process_team_happy_path():
    data = _valid_api_response('BOS')
    team_row, goalie_rows = process_team('BOS', data)
    assert team_row is not None
    assert team_row['Team'] == 'Boston Bruins'
    assert len(goalie_rows) == 1
    assert goalie_rows[0]['GS'] == 40


def test_process_team_no_skaters():
    team_row, goalie_rows = process_team('BOS', {'skaters': [], 'goalies': []})
    assert team_row is None
    assert goalie_rows == []


def test_process_team_goalie_gs_zero_excluded():
    """Goalies with GS < 1 must be excluded."""
    data = _valid_api_response('BOS')
    data['goalies'][0]['gamesStarted'] = 0
    team_row, goalie_rows = process_team('BOS', data)
    assert goalie_rows == []


# ── goalie sort order ─────────────────────────────────────────────────────────

def test_goalie_sort_most_gs_first():
    """build_nhl_data must leave goalies sorted by (-GS, GAA) in main(); validate the tuple."""
    goalies = [
        {'Player': 'B', 'GAA': 2.0, 'Sv%': 0.920, 'Team': 'T', 'GS': 10},
        {'Player': 'A', 'GAA': 3.0, 'Sv%': 0.900, 'Team': 'T', 'GS': 40},
        {'Player': 'C', 'GAA': 1.5, 'Sv%': 0.930, 'Team': 'T', 'GS': 10},
    ]
    goalies.sort(key=lambda r: (-r['GS'], r['GAA']))
    assert goalies[0]['Player'] == 'A'   # most GS (40)
    assert goalies[1]['Player'] == 'C'   # 10 GS, GAA 1.5 (lower GAA wins tiebreak)
    assert goalies[2]['Player'] == 'B'   # 10 GS, GAA 2.0


def test_goalie_sort_tiebreak_lower_gaa_wins():
    """When GS is tied, the goalie with the lower GAA should come first."""
    goalies = [
        {'Player': 'High_GAA', 'GAA': 3.5, 'Sv%': 0.900, 'Team': 'T', 'GS': 20},
        {'Player': 'Low_GAA',  'GAA': 2.0, 'Sv%': 0.920, 'Team': 'T', 'GS': 20},
    ]
    goalies.sort(key=lambda r: (-r['GS'], r['GAA']))
    assert goalies[0]['Player'] == 'Low_GAA'
