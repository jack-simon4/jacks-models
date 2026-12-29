"""
Tests for Step 3 + pre-step-4 + Step 4: exit-code, lookback, partial-failure,
and spreadEdge backfill changes in update_*_results.py.

Covers:
  - fetch_completed_games() returns ([], [], True) when all ESPN/CFBD requests fail
  - fetch_completed_games() returns ([], [], False) when requests succeed but no games
  - fetch_completed_games() returns (games, [], False) on full success
  - Partial failure: (games, failed_dates, False) when some (not all) requests fail
  - update_X_results() calls sys.exit(1) when all_failed=True
  - update_X_results() returns normally when no games but API was reachable
  - NHL fetch_scores() returns (list, bool) correctly
  - LOOKBACK_DAYS constant is 7 for NBA/NCAAM
  - Failed dates from today's run are within tomorrow's 7-day lookback window
"""

import os
import sys
from datetime import date, timedelta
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


def _nba_event(h_abbr='BOS', a_abbr='LAL', h_score=120, a_score=110):
    """Minimal ESPN NBA event that passes all filters in fetch_completed_games."""
    return {
        'id': 'evt_test',
        'date': '2026-01-01T00:00:00Z',
        'competitions': [{
            'status': {'type': {'completed': True}},
            'competitors': [
                {'homeAway': 'home', 'team': {'abbreviation': h_abbr}, 'score': str(h_score)},
                {'homeAway': 'away', 'team': {'abbreviation': a_abbr}, 'score': str(a_score)},
            ],
            'odds': [],
        }],
    }


# ── NBA ───────────────────────────────────────────────────────────────────────

class TestNBAFetch:
    def test_lookback_is_7(self):
        from update_nba_results import LOOKBACK_DAYS
        assert LOOKBACK_DAYS == 7

    def test_all_requests_fail_returns_all_failed_true(self):
        from update_nba_results import fetch_completed_games
        with patch('requests.get', side_effect=_error_get):
            games, failed_dates, all_failed = fetch_completed_games()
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
            games, failed_dates, all_failed = fetch_completed_games()
        assert games == []
        assert all_failed is False  # not ALL failed

    def test_success_no_games_returns_false(self):
        from update_nba_results import fetch_completed_games
        with patch('requests.get', return_value=_ok_resp()):
            games, failed_dates, all_failed = fetch_completed_games()
        assert games == []
        assert all_failed is False

    def test_partial_failure_returns_failed_dates(self):
        """When one date fails, it appears in failed_dates and all_failed is False."""
        from update_nba_results import fetch_completed_games
        fail_date = (date.today() - timedelta(days=2)).strftime('%Y%m%d')

        def mock_get(url, **kw):
            if fail_date in url:
                raise Exception('simulated error')
            return _ok_resp()

        with patch('requests.get', side_effect=mock_get):
            games, failed_dates, all_failed = fetch_completed_games()

        assert fail_date in failed_dates
        assert len(failed_dates) == 1
        assert all_failed is False

    def test_partial_failure_grades_successful_dates(self):
        """When day N fails, games from other days are still returned."""
        from update_nba_results import fetch_completed_games
        fail_date    = (date.today() - timedelta(days=3)).strftime('%Y%m%d')
        success_date = (date.today() - timedelta(days=4)).strftime('%Y%m%d')

        def mock_get(url, **kw):
            if fail_date in url:
                raise Exception('simulated network error')
            resp = MagicMock()
            resp.status_code = 200
            if success_date in url:
                resp.json.return_value = {'events': [_nba_event()]}
            else:
                resp.json.return_value = {'events': []}
            resp.raise_for_status.return_value = None
            return resp

        with patch('requests.get', side_effect=mock_get):
            games, failed_dates, all_failed = fetch_completed_games()

        assert fail_date in failed_dates
        assert len(games) == 1
        assert all_failed is False

    def test_failed_date_in_next_run_lookback(self):
        """Any date that fails today (offsets 1–6) is within tomorrow's 7-day lookback.

        The lookback window always covers the last LOOKBACK_DAYS days relative to
        the current run date.  A date missed on run T is at offset (orig_offset + 1)
        on run T+1.  As long as orig_offset ≤ LOOKBACK_DAYS-1 it stays inside the
        window, so the next run automatically retries it without any extra logic.
        """
        from update_nba_results import LOOKBACK_DAYS
        today    = date.today()
        tomorrow = today + timedelta(days=1)

        next_run_dates = {
            (tomorrow - timedelta(days=d)).strftime('%Y%m%d')
            for d in range(1, LOOKBACK_DAYS + 1)
        }

        for offset in range(1, LOOKBACK_DAYS):  # offsets 1 .. LOOKBACK_DAYS-1
            failed_date = (today - timedelta(days=offset)).strftime('%Y%m%d')
            assert failed_date in next_run_dates, (
                f'Offset-{offset} date {failed_date} not found in tomorrow\'s lookback range'
            )


class TestNBAExitCode:
    def test_exits_1_when_all_failed(self):
        from update_nba_results import update_nba_results
        with patch('update_nba_results.SA_JSON', 'dummy'), \
             patch('update_nba_results.fetch_completed_games', return_value=([], [], True)), \
             patch('update_nba_results.update_freshness'):
            with pytest.raises(SystemExit) as exc_info:
                update_nba_results()
        assert exc_info.value.code == 1

    def test_no_exit_when_no_games_but_api_ok(self):
        from update_nba_results import update_nba_results
        with patch('update_nba_results.SA_JSON', 'dummy'), \
             patch('update_nba_results.fetch_completed_games', return_value=([], [], False)), \
             patch('update_nba_results.update_freshness'):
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
            games, failed_dates, all_failed = fetch_completed_games()
        assert games == []
        assert all_failed is True

    def test_success_no_games_returns_false(self):
        from update_ncaam_results import fetch_completed_games
        with patch('requests.get', return_value=_ok_resp()):
            games, failed_dates, all_failed = fetch_completed_games()
        assert games == []
        assert all_failed is False

    def test_partial_failure_returns_failed_dates(self):
        from update_ncaam_results import fetch_completed_games
        fail_date = (date.today() - timedelta(days=2)).strftime('%Y%m%d')

        def mock_get(url, **kw):
            if fail_date in url:
                raise Exception('simulated error')
            return _ok_resp()

        with patch('requests.get', side_effect=mock_get):
            games, failed_dates, all_failed = fetch_completed_games()

        assert fail_date in failed_dates
        assert all_failed is False

    def test_failed_date_in_next_run_lookback(self):
        from update_ncaam_results import LOOKBACK_DAYS
        today    = date.today()
        tomorrow = today + timedelta(days=1)
        next_run = {
            (tomorrow - timedelta(days=d)).strftime('%Y%m%d')
            for d in range(1, LOOKBACK_DAYS + 1)
        }
        for offset in range(1, LOOKBACK_DAYS):
            assert (today - timedelta(days=offset)).strftime('%Y%m%d') in next_run


class TestNCAAMExitCode:
    def test_exits_1_when_all_failed(self):
        from update_ncaam_results import update_ncaam_results
        with patch('update_ncaam_results.SA_JSON', 'dummy'), \
             patch('update_ncaam_results.fetch_completed_games', return_value=([], [], True)), \
             patch('update_ncaam_results.update_freshness'):
            with pytest.raises(SystemExit) as exc_info:
                update_ncaam_results()
        assert exc_info.value.code == 1

    def test_no_exit_when_no_games_api_ok(self):
        from update_ncaam_results import update_ncaam_results
        with patch('update_ncaam_results.SA_JSON', 'dummy'), \
             patch('update_ncaam_results.fetch_completed_games', return_value=([], [], False)), \
             patch('update_ncaam_results.update_freshness'):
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
             patch('update_nhl_results.fetch_scores', return_value=([], True)), \
             patch('update_nhl_results.update_freshness'):
            with pytest.raises(SystemExit) as exc_info:
                update_nhl_results()
        assert exc_info.value.code == 1

    def test_no_exit_when_no_games_api_ok(self):
        from update_nhl_results import update_nhl_results
        with patch('update_nhl_results.SA_JSON', 'dummy'), \
             patch('update_nhl_results.fetch_scores', return_value=([], False)), \
             patch('update_nhl_results.update_freshness'):
            update_nhl_results()


# ── NCAAF ─────────────────────────────────────────────────────────────────────

class TestNCAAFFetch:
    def test_no_key_returns_empty_not_failed(self):
        from update_ncaaf_results import fetch_completed_games
        with patch('update_ncaaf_results.CFBD_API_KEY', ''):
            games, failed_weeks, all_failed = fetch_completed_games()
        assert games == []
        assert failed_weeks == []
        assert all_failed is False  # missing key is a no-op, not a failure

    def test_all_requests_fail_returns_all_failed_true(self):
        from update_ncaaf_results import fetch_completed_games
        with patch('update_ncaaf_results.CFBD_API_KEY', 'test_key'), \
             patch('requests.get', side_effect=_error_get):
            games, failed_weeks, all_failed = fetch_completed_games()
        assert games == []
        assert all_failed is True

    def test_partial_failure_populates_failed_weeks(self):
        """When one week errors on all variants, it appears in failed_weeks."""
        from update_ncaaf_results import fetch_completed_games, current_week
        from datetime import datetime, timezone
        now  = datetime.now(timezone.utc)
        week = current_week(now)

        call_n = [0]
        def mock_get(url, **kw):
            call_n[0] += 1
            # first request (meta-ish, actually the first week variant) errors
            if call_n[0] <= 3:
                raise Exception('simulated error')
            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = []
            resp.raise_for_status.return_value = None
            return resp

        with patch('update_ncaaf_results.CFBD_API_KEY', 'test_key'), \
             patch('requests.get', side_effect=mock_get):
            games, failed_weeks, all_failed = fetch_completed_games()

        assert len(failed_weeks) >= 1
        assert all_failed is False


class TestNCAAFExitCode:
    def test_exits_1_when_all_failed(self):
        from update_ncaaf_results import update_ncaaf_results
        with patch('update_ncaaf_results.SA_JSON', 'dummy'), \
             patch('update_ncaaf_results.fetch_completed_games', return_value=([], [], True)), \
             patch('update_ncaaf_results.update_freshness'):
            with pytest.raises(SystemExit) as exc_info:
                update_ncaaf_results()
        assert exc_info.value.code == 1

    def test_no_exit_when_no_games_api_ok(self):
        from update_ncaaf_results import update_ncaaf_results
        with patch('update_ncaaf_results.SA_JSON', 'dummy'), \
             patch('update_ncaaf_results.fetch_completed_games', return_value=([], [], False)), \
             patch('update_ncaaf_results.update_freshness'):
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
            games, failed_weeks, all_failed = fetch_espn_full_games()
        assert games == []
        assert all_failed is True

    def test_one_week_succeeds_no_games_not_all_failed(self):
        from update_nfl_results import fetch_espn_full_games
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {'week': {'number': 5}, 'season': {'year': 2026}, 'events': []}
        resp.raise_for_status.return_value = None
        with patch('requests.get', return_value=resp):
            games, failed_weeks, all_failed = fetch_espn_full_games()
        assert all_failed is False

    def test_partial_failure_populates_failed_weeks(self):
        """When some week requests fail, failed_weeks is non-empty and all_failed is False."""
        from update_nfl_results import fetch_espn_full_games
        meta_resp = MagicMock()
        meta_resp.status_code = 200
        meta_resp.json.return_value = {'week': {'number': 10}, 'season': {'year': 2026}}

        call_n = [0]
        def _get(url, **kw):
            call_n[0] += 1
            if call_n[0] == 1:
                return meta_resp  # meta ok
            if call_n[0] == 2:
                raise Exception('week error')  # first week fails
            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = {'events': []}
            resp.raise_for_status.return_value = None
            return resp  # remaining weeks succeed

        with patch('requests.get', side_effect=_get):
            games, failed_weeks, all_failed = fetch_espn_full_games()

        assert len(failed_weeks) == 1
        assert all_failed is False


# ── Step 4: spreadEdge backfill helper ────────────────────────────────────────

class TestMaybeAddSpreadEdge:
    """Unit tests for _maybe_add_spread_edge in update_nba_results."""

    def test_computes_spread_edge_when_predictions_exist(self):
        """When d has vegasSpread and existing_data has predictions, spreadEdge is added."""
        from update_nba_results import _maybe_add_spread_edge
        d        = {'vegasSpread': -5.5}
        existing = {'predictedHomeScore': 115.0, 'predictedAwayScore': 108.0, 'spreadEdge': None}
        _maybe_add_spread_edge(d, existing)
        # (115 - 108) - (-5.5) = 7 + 5.5 = 12.5
        assert d['spreadEdge'] == 12.5

    def test_no_op_when_vegasspread_absent_from_dict(self):
        """If d has no vegasSpread, nothing is written."""
        from update_nba_results import _maybe_add_spread_edge
        d        = {'actualHomeScore': 120}
        existing = {'predictedHomeScore': 115.0, 'predictedAwayScore': 108.0, 'spreadEdge': None}
        _maybe_add_spread_edge(d, existing)
        assert 'spreadEdge' not in d

    def test_no_op_when_predictions_absent(self):
        """Without predicted scores, spreadEdge cannot be computed — d is unchanged."""
        from update_nba_results import _maybe_add_spread_edge
        d        = {'vegasSpread': -5.5}
        existing = {'predictedHomeScore': None, 'predictedAwayScore': None, 'spreadEdge': None}
        _maybe_add_spread_edge(d, existing)
        assert 'spreadEdge' not in d

    def test_does_not_overwrite_existing_spread_edge(self):
        """If spreadEdge is already in existing_data (written by picks script), it is not overwritten."""
        from update_nba_results import _maybe_add_spread_edge
        d        = {'vegasSpread': -5.5}
        existing = {'predictedHomeScore': 115.0, 'predictedAwayScore': 108.0, 'spreadEdge': 3.5}
        _maybe_add_spread_edge(d, existing)
        assert 'spreadEdge' not in d  # 3.5 stays in the existing doc; we don't add it to the update dict

    def test_missing_prediction_keys_treated_as_none(self):
        """Existing doc with no predictedHomeScore key at all → no spreadEdge written."""
        from update_nba_results import _maybe_add_spread_edge
        d        = {'vegasSpread': -5.5}
        existing = {}
        _maybe_add_spread_edge(d, existing)
        assert 'spreadEdge' not in d
