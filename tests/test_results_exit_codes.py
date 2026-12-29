"""
Tests for Step 3: exit-code and lookback changes in update_*_results.py

Covers:
  - fetch_completed_games() returns ([], True) when all ESPN/CFBD requests fail
  - fetch_completed_games() returns ([], False) when requests succeed but no games
  - fetch_completed_games() returns (games, False) when requests succeed with games
  - update_X_results() calls sys.exit(1) when all_failed=True
  - update_X_results() returns normally when no games but API was reachable
  - NHL fetch_scores() returns (list, bool) correctly
  - LOOKBACK_DAYS constant is 7 for NBA/NCAAM
"""

import os
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))


# ── helpers ───────────────────────────────────────────────────────────────────

def _ok_resp(events=None):
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {'events': events or []}
    resp.raise_for_status.return_value = None
    return resp


def _error_get(*args, **kwargs):
    raise Exception('connection error')


# ── NBA ───────────────────────────────────────────────────────────────────────

class TestNBAFetch:
    def test_lookback_is_7(self):
        from update_nba_results import LOOKBACK_DAYS
        assert LOOKBACK_DAYS == 7

    def test_all_requests_fail_returns_all_failed_true(self):
        from update_nba_results import fetch_completed_games
        with patch('requests.get', side_effect=_error_get):
            games, all_failed = fetch_completed_games()
        assert games == []
        assert all_failed is True

    def test_one_request_succeeds_no_games_all_failed_false(self):
        from update_nba_results import fetch_completed_games
        call_n = [0]
        def _get(url, **kw):
            call_n[0] += 1
            if call_n[0] < 7:
                raise Exception('connection error')
            return _ok_resp()   # last request succeeds, no games
        with patch('requests.get', side_effect=_get):
            games, all_failed = fetch_completed_games()
        assert games == []
        assert all_failed is False  # not ALL failed

    def test_success_no_games_returns_false(self):
        from update_nba_results import fetch_completed_games
        with patch('requests.get', return_value=_ok_resp()):
            games, all_failed = fetch_completed_games()
        assert games == []
        assert all_failed is False


class TestNBAExitCode:
    def test_exits_1_when_all_failed(self):
        from update_nba_results import update_nba_results
        with patch('update_nba_results.SA_JSON', 'dummy'), \
             patch('update_nba_results.fetch_completed_games', return_value=([], True)):
            with pytest.raises(SystemExit) as exc_info:
                update_nba_results()
        assert exc_info.value.code == 1

    def test_no_exit_when_no_games_but_api_ok(self):
        from update_nba_results import update_nba_results
        with patch('update_nba_results.SA_JSON', 'dummy'), \
             patch('update_nba_results.fetch_completed_games', return_value=([], False)):
            update_nba_results()   # must not raise

    def test_no_exit_when_sa_json_missing(self):
        from update_nba_results import update_nba_results
        with patch('update_nba_results.SA_JSON', ''):
            update_nba_results()   # must not raise


# ── NCAAM ─────────────────────────────────────────────────────────────────────

class TestNCAAMFetch:
    def test_lookback_is_7(self):
        from update_ncaam_results import LOOKBACK_DAYS
        assert LOOKBACK_DAYS == 7

    def test_all_requests_fail_returns_all_failed_true(self):
        from update_ncaam_results import fetch_completed_games
        with patch('requests.get', side_effect=_error_get):
            games, all_failed = fetch_completed_games()
        assert games == []
        assert all_failed is True

    def test_success_no_games_returns_false(self):
        from update_ncaam_results import fetch_completed_games
        with patch('requests.get', return_value=_ok_resp()):
            games, all_failed = fetch_completed_games()
        assert games == []
        assert all_failed is False


class TestNCAAMExitCode:
    def test_exits_1_when_all_failed(self):
        from update_ncaam_results import update_ncaam_results
        with patch('update_ncaam_results.SA_JSON', 'dummy'), \
             patch('update_ncaam_results.fetch_completed_games', return_value=([], True)):
            with pytest.raises(SystemExit) as exc_info:
                update_ncaam_results()
        assert exc_info.value.code == 1

    def test_no_exit_when_no_games_api_ok(self):
        from update_ncaam_results import update_ncaam_results
        with patch('update_ncaam_results.SA_JSON', 'dummy'), \
             patch('update_ncaam_results.fetch_completed_games', return_value=([], False)):
            update_ncaam_results()


# ── NHL ───────────────────────────────────────────────────────────────────────

class TestNHLFetchScores:
    def test_success_returns_games_no_error(self):
        from update_nhl_results import fetch_scores
        resp = MagicMock()
        resp.json.return_value = {'games': [{'id': 1, 'gameState': 'FINAL'}]}
        resp.raise_for_status.return_value = None
        with patch('requests.get', return_value=resp):
            games, had_error = fetch_scores('2026-01-01')
        assert len(games) == 1
        assert had_error is False

    def test_http_exception_returns_empty_true(self):
        from update_nhl_results import fetch_scores
        with patch('requests.get', side_effect=_error_get):
            games, had_error = fetch_scores('2026-01-01')
        assert games == []
        assert had_error is True

    def test_non_200_returns_empty_true(self):
        from update_nhl_results import fetch_scores
        resp = MagicMock()
        resp.raise_for_status.side_effect = Exception('503 Service Unavailable')
        with patch('requests.get', return_value=resp):
            games, had_error = fetch_scores('2026-01-01')
        assert games == []
        assert had_error is True


class TestNHLExitCode:
    def test_exits_1_when_all_dates_fail(self):
        from update_nhl_results import update_nhl_results
        with patch('update_nhl_results.SA_JSON', 'dummy'), \
             patch('update_nhl_results.fetch_scores', return_value=([], True)):
            with pytest.raises(SystemExit) as exc_info:
                update_nhl_results()
        assert exc_info.value.code == 1

    def test_no_exit_when_no_games_api_ok(self):
        from update_nhl_results import update_nhl_results
        with patch('update_nhl_results.SA_JSON', 'dummy'), \
             patch('update_nhl_results.fetch_scores', return_value=([], False)):
            update_nhl_results()


# ── NCAAF ─────────────────────────────────────────────────────────────────────

class TestNCAAFFetch:
    def test_no_key_returns_empty_not_failed(self):
        from update_ncaaf_results import fetch_completed_games
        with patch('update_ncaaf_results.CFBD_API_KEY', ''):
            games, all_failed = fetch_completed_games()
        assert games == []
        assert all_failed is False  # missing key is a no-op, not a failure

    def test_all_requests_fail_returns_all_failed_true(self):
        from update_ncaaf_results import fetch_completed_games
        with patch('update_ncaaf_results.CFBD_API_KEY', 'test_key'), \
             patch('requests.get', side_effect=_error_get):
            games, all_failed = fetch_completed_games()
        assert games == []
        assert all_failed is True


class TestNCAAFExitCode:
    def test_exits_1_when_all_failed(self):
        from update_ncaaf_results import update_ncaaf_results
        with patch('update_ncaaf_results.SA_JSON', 'dummy'), \
             patch('update_ncaaf_results.fetch_completed_games', return_value=([], True)):
            with pytest.raises(SystemExit) as exc_info:
                update_ncaaf_results()
        assert exc_info.value.code == 1

    def test_no_exit_when_no_games_api_ok(self):
        from update_ncaaf_results import update_ncaaf_results
        with patch('update_ncaaf_results.SA_JSON', 'dummy'), \
             patch('update_ncaaf_results.fetch_completed_games', return_value=([], False)):
            update_ncaaf_results()


# ── NFL ───────────────────────────────────────────────────────────────────────

class TestNFLFetchESPN:
    def test_all_week_requests_fail_returns_all_failed_true(self):
        from update_nfl_results import fetch_espn_full_games
        # Let the meta fetch succeed (so we get a valid week range) but all week fetches fail
        meta_resp = MagicMock()
        meta_resp.status_code = 200
        meta_resp.json.return_value = {'week': {'number': 10}, 'season': {'year': 2026}}
        call_n = [0]
        def _get(url, **kw):
            call_n[0] += 1
            if call_n[0] == 1:
                return meta_resp  # meta fetch ok
            raise Exception('connection error')  # all week fetches fail
        with patch('requests.get', side_effect=_get):
            games, all_failed = fetch_espn_full_games()
        assert games == []
        assert all_failed is True

    def test_one_week_succeeds_no_games_not_all_failed(self):
        from update_nfl_results import fetch_espn_full_games
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {'week': {'number': 5}, 'season': {'year': 2026}, 'events': []}
        resp.raise_for_status.return_value = None
        with patch('requests.get', return_value=resp):
            games, all_failed = fetch_espn_full_games()
        assert all_failed is False
