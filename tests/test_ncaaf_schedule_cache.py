"""
Tests for step 11: NCAAF zero-CFBD-on-normal-day schedule-cache logic.

Covers:
  - _load_schedule_cache / _save_schedule_cache (generate_ncaaf_picks)
  - _cfbd_call_count increments in _cfbd_get (both scripts)
  - Normal day: generate_ncaaf_picks uses cache, skips fetch_schedule + load_lines
  - NCAAF_BACKFILL=true bypasses cache and calls fetch_schedule
  - No cache file → falls back to CFBD
  - _fetch_scores_espn: matches completed games by team+date, normalises names
  - update_ncaaf_results: zero CFBD calls when schedule cache present
"""

import json
import os
import sys
import unittest.mock as mock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import generate_ncaaf_picks as gen
import update_ncaaf_results as upd


# ── helpers ────────────────────────────────────────────────────────────────

def _mock_stats():
    return {
        'oRating': 1.1, 'dRating': 0.9,
        'wYdsPlay': 6.0, 'wdYdsPlay': 5.5,
        'wYdsPt': 15.0, 'wdYdsPt': 14.0,
        'PlaysGame': 68.0, 'dPlaysGame': 68.0,
        'HomeAdv': 2.5,
    }


def _write_cache(path, year=2026, weeks=None, games=None):
    games = games or [{'id': 99, 'homeTeam': 'Alabama', 'awayTeam': 'Auburn',
                       'startDate': '2026-09-05T19:00Z',
                       'homePoints': None, 'awayPoints': None}]
    with open(path, 'w') as f:
        json.dump({'year': year, 'weeks': weeks or [1, 2], 'games': games,
                   'fetchedAt': '2026-09-06T00:00:00+00:00'}, f)


# ── _load_schedule_cache (generate_ncaaf_picks) ────────────────────────────

class TestScheduleCacheLoad:
    def test_miss_when_file_absent(self, tmp_path, monkeypatch):
        monkeypatch.setattr(gen, 'SCHEDULE_CACHE_PATH', str(tmp_path / 'missing.json'))
        assert gen._load_schedule_cache(2026, [1, 2]) is None

    def test_miss_on_year_mismatch(self, tmp_path, monkeypatch):
        p = str(tmp_path / 'cache.json')
        _write_cache(p, year=2025)
        monkeypatch.setattr(gen, 'SCHEDULE_CACHE_PATH', p)
        assert gen._load_schedule_cache(2026, [1, 2]) is None

    def test_miss_on_weeks_mismatch(self, tmp_path, monkeypatch):
        p = str(tmp_path / 'cache.json')
        _write_cache(p, weeks=[1, 2, 3])
        monkeypatch.setattr(gen, 'SCHEDULE_CACHE_PATH', p)
        assert gen._load_schedule_cache(2026, [1, 2]) is None

    def test_hit_returns_games(self, tmp_path, monkeypatch):
        p = str(tmp_path / 'cache.json')
        _write_cache(p, year=2026, weeks=[1, 2])
        monkeypatch.setattr(gen, 'SCHEDULE_CACHE_PATH', p)
        result = gen._load_schedule_cache(2026, [1, 2])
        assert isinstance(result, list) and len(result) == 1
        assert result[0]['id'] == 99

    def test_save_then_load_roundtrip(self, tmp_path, monkeypatch):
        monkeypatch.setattr(gen, 'SCHEDULE_CACHE_PATH', str(tmp_path / 'cache.json'))
        games = [{'id': 42, 'homeTeam': 'Ohio State', 'awayTeam': 'Michigan'}]
        gen._save_schedule_cache(2026, [1, 2, 3], games)
        result = gen._load_schedule_cache(2026, [1, 2, 3])
        assert result == games

    def test_miss_on_empty_games_list(self, tmp_path, monkeypatch):
        p = str(tmp_path / 'cache.json')
        with open(p, 'w') as f:
            json.dump({'year': 2026, 'weeks': [1, 2], 'games': []}, f)
        monkeypatch.setattr(gen, 'SCHEDULE_CACHE_PATH', p)
        assert gen._load_schedule_cache(2026, [1, 2]) is None


# ── _cfbd_call_count ───────────────────────────────────────────────────────

class TestCfbdCallCount:
    def test_picks_count_increments(self, monkeypatch):
        resp = mock.MagicMock()
        resp.status_code = 200
        resp.json.return_value = []
        monkeypatch.setattr('requests.get', mock.Mock(return_value=resp))
        monkeypatch.setattr(gen, '_cfbd_paused', False)
        monkeypatch.setattr(gen, '_cfbd_call_count', 0)
        monkeypatch.setattr(gen, 'API_KEY', 'test-key')

        gen._cfbd_get(gen.BASE + '/games', {'year': 2026}, 'test1')
        assert gen._cfbd_call_count == 1
        gen._cfbd_get(gen.BASE + '/games', {'year': 2026}, 'test2')
        assert gen._cfbd_call_count == 2

    def test_picks_count_does_not_increment_when_paused(self, monkeypatch):
        monkeypatch.setattr(gen, '_cfbd_paused', True)
        monkeypatch.setattr(gen, '_cfbd_call_count', 0)
        gen._cfbd_get(gen.BASE + '/games', {}, 'test')
        assert gen._cfbd_call_count == 0

    def test_results_count_increments(self, monkeypatch):
        resp = mock.MagicMock()
        resp.status_code = 200
        resp.json.return_value = []
        monkeypatch.setattr('requests.get', mock.Mock(return_value=resp))
        monkeypatch.setattr(upd, '_cfbd_paused', False)
        monkeypatch.setattr(upd, '_cfbd_call_count', 0)
        monkeypatch.setattr(upd, 'CFBD_API_KEY', 'test-key')

        upd._cfbd_get('/games', {'year': 2026})
        assert upd._cfbd_call_count == 1

    def test_results_count_does_not_increment_when_paused(self, monkeypatch):
        monkeypatch.setattr(upd, '_cfbd_paused', True)
        monkeypatch.setattr(upd, '_cfbd_call_count', 0)
        upd._cfbd_get('/games', {})
        assert upd._cfbd_call_count == 0


# ── Normal-day: generate_ncaaf_picks cache behaviour ──────────────────────

class TestNormalDayPicksZeroCfbd:
    def _setup_common(self, tmp_path, monkeypatch, *, backfill=False, cache_year=2026,
                      cache_weeks=None):
        p = str(tmp_path / 'cache.json')
        _write_cache(p, year=cache_year, weeks=cache_weeks or [1, 2])
        monkeypatch.setattr(gen, 'SCHEDULE_CACHE_PATH', p)
        monkeypatch.setattr(gen, 'NCAAF_BACKFILL', backfill)
        monkeypatch.setattr(gen, '_cfbd_paused', False)
        monkeypatch.setattr(gen, '_cfbd_call_count', 0)
        monkeypatch.setattr(gen, 'load_espn_lines_ncaaf', lambda: {})
        monkeypatch.setattr(gen, 'save_to_firestore', lambda *a: None)
        monkeypatch.setattr(gen, 'load_stats',
                            lambda: {'Alabama': _mock_stats(), 'Auburn': _mock_stats()})
        monkeypatch.setattr(gen, 'current_ncaaf_weeks', lambda now: [1, 2])
        monkeypatch.setattr(gen, 'OUTPUT', str(tmp_path / 'picks.json'))
        return p

    def test_uses_cache_skips_fetch_schedule_and_load_lines(self, tmp_path, monkeypatch):
        self._setup_common(tmp_path, monkeypatch, backfill=False)
        fetch_called = []
        monkeypatch.setattr(gen, 'fetch_schedule',
                            lambda *a, **kw: fetch_called.append('fetch') or [])
        monkeypatch.setattr(gen, 'load_lines',
                            lambda *a, **kw: fetch_called.append('lines') or {})
        monkeypatch.setattr(gen, 'fetch_schedule_espn', lambda *a: [])

        gen.generate_ncaaf_picks()

        assert 'fetch' not in fetch_called, 'fetch_schedule must not be called on normal day'
        assert 'lines' not in fetch_called, 'load_lines must not be called on normal day'
        assert gen._cfbd_call_count == 0

    def test_backfill_bypasses_cache(self, tmp_path, monkeypatch):
        self._setup_common(tmp_path, monkeypatch, backfill=True)
        fetch_called = []
        monkeypatch.setattr(gen, 'fetch_schedule',
                            lambda *a, **kw: fetch_called.append('fetch') or [])
        monkeypatch.setattr(gen, 'fetch_schedule_espn', lambda *a: [])
        monkeypatch.setattr(gen, 'load_lines', lambda *a, **kw: {})

        gen.generate_ncaaf_picks()

        assert 'fetch' in fetch_called, 'fetch_schedule must be called on backfill'

    def test_no_cache_falls_back_to_cfbd(self, tmp_path, monkeypatch):
        monkeypatch.setattr(gen, 'SCHEDULE_CACHE_PATH', str(tmp_path / 'missing.json'))
        monkeypatch.setattr(gen, 'NCAAF_BACKFILL', False)
        monkeypatch.setattr(gen, '_cfbd_paused', False)
        monkeypatch.setattr(gen, '_cfbd_call_count', 0)
        fetch_called = []
        monkeypatch.setattr(gen, 'fetch_schedule',
                            lambda *a, **kw: fetch_called.append('fetch') or [])
        monkeypatch.setattr(gen, 'fetch_schedule_espn', lambda *a: [])
        monkeypatch.setattr(gen, 'load_lines', lambda *a, **kw: {})
        monkeypatch.setattr(gen, 'load_espn_lines_ncaaf', lambda: {})
        monkeypatch.setattr(gen, 'save_to_firestore', lambda *a: None)
        monkeypatch.setattr(gen, 'load_stats', lambda: {'Alabama': _mock_stats()})
        monkeypatch.setattr(gen, 'current_ncaaf_weeks', lambda now: [1, 2])
        monkeypatch.setattr(gen, 'OUTPUT', str(tmp_path / 'picks.json'))

        gen.generate_ncaaf_picks()

        assert 'fetch' in fetch_called, 'fetch_schedule must be called when cache absent'

    def test_cfbd_schedule_saved_to_cache_on_backfill(self, tmp_path, monkeypatch):
        monkeypatch.setattr(gen, 'SCHEDULE_CACHE_PATH', str(tmp_path / 'cache.json'))
        monkeypatch.setattr(gen, 'NCAAF_BACKFILL', True)
        monkeypatch.setattr(gen, '_cfbd_paused', False)
        monkeypatch.setattr(gen, '_cfbd_call_count', 0)
        fresh_games = [{'id': 77, 'homeTeam': 'Alabama', 'awayTeam': 'Auburn',
                        'startDate': '2026-09-05T19:00Z',
                        'homePoints': None, 'awayPoints': None}]
        monkeypatch.setattr(gen, 'fetch_schedule', lambda *a, **kw: fresh_games)
        monkeypatch.setattr(gen, 'fetch_schedule_espn', lambda *a: [])
        monkeypatch.setattr(gen, 'load_lines', lambda *a, **kw: {})
        monkeypatch.setattr(gen, 'load_espn_lines_ncaaf', lambda: {})
        monkeypatch.setattr(gen, 'save_to_firestore', lambda *a: None)
        monkeypatch.setattr(gen, 'load_stats',
                            lambda: {'Alabama': _mock_stats(), 'Auburn': _mock_stats()})
        monkeypatch.setattr(gen, 'current_ncaaf_weeks', lambda now: [1, 2])
        monkeypatch.setattr(gen, 'OUTPUT', str(tmp_path / 'picks.json'))

        gen.generate_ncaaf_picks()

        with open(str(tmp_path / 'cache.json')) as f:
            saved = json.load(f)
        assert saved['games'][0]['id'] == 77


# ── _fetch_scores_espn ─────────────────────────────────────────────────────

def _espn_event(home_loc, away_loc, h_pts, a_pts, date='2026-09-05', completed=True):
    return {
        'date': f'{date}T19:00Z',
        'competitions': [{
            'status': {'type': {'completed': completed}},
            'competitors': [
                {'homeAway': 'home', 'team': {'location': home_loc}, 'score': str(h_pts)},
                {'homeAway': 'away', 'team': {'location': away_loc}, 'score': str(a_pts)},
            ],
        }],
    }


def _espn_resp(events):
    r = mock.MagicMock()
    r.status_code = 200
    r.json.return_value = {'events': events}
    return r


class TestFetchScoresEspn:
    def test_matches_completed_game(self, monkeypatch):
        cache = [{'id': 42, 'homeTeam': 'Alabama', 'awayTeam': 'Auburn',
                  'startDate': '2026-09-05T19:00Z'}]
        monkeypatch.setattr('requests.get',
                            mock.Mock(return_value=_espn_resp([
                                _espn_event('Alabama', 'Auburn', 35, 28)
                            ])))
        monkeypatch.setattr(upd.time, 'sleep', lambda s: None)
        result = upd._fetch_scores_espn(cache)
        assert result == {42: {'homeScore': 35, 'awayScore': 28}}

    def test_skips_incomplete_game(self, monkeypatch):
        cache = [{'id': 42, 'homeTeam': 'Alabama', 'awayTeam': 'Auburn',
                  'startDate': '2026-09-05T19:00Z'}]
        monkeypatch.setattr('requests.get',
                            mock.Mock(return_value=_espn_resp([
                                _espn_event('Alabama', 'Auburn', 0, 0, completed=False)
                            ])))
        monkeypatch.setattr(upd.time, 'sleep', lambda s: None)
        assert upd._fetch_scores_espn(cache) == {}

    def test_cfbd_name_normalised_to_espn(self, monkeypatch):
        """'Ole Miss' in CFBD cache matches 'Mississippi' in ESPN."""
        cache = [{'id': 55, 'homeTeam': 'Ole Miss', 'awayTeam': 'Auburn',
                  'startDate': '2026-10-03T19:00Z'}]
        monkeypatch.setattr('requests.get',
                            mock.Mock(return_value=_espn_resp([
                                _espn_event('Mississippi', 'Auburn', 42, 21,
                                            date='2026-10-03')
                            ])))
        monkeypatch.setattr(upd.time, 'sleep', lambda s: None)
        result = upd._fetch_scores_espn(cache)
        assert 55 in result
        assert result[55]['homeScore'] == 42

    def test_returns_empty_when_no_match(self, monkeypatch):
        cache = [{'id': 99, 'homeTeam': 'NoTeam', 'awayTeam': 'NoTeam2',
                  'startDate': '2026-09-05T00:00Z'}]
        monkeypatch.setattr('requests.get',
                            mock.Mock(return_value=_espn_resp([
                                _espn_event('Alabama', 'Auburn', 35, 28)
                            ])))
        monkeypatch.setattr(upd.time, 'sleep', lambda s: None)
        assert upd._fetch_scores_espn(cache) == {}

    def test_returns_empty_on_empty_cache(self):
        result = upd._fetch_scores_espn([])
        assert result == {}


# ── update_ncaaf_results: zero CFBD with cache ─────────────────────────────

class TestResultsZeroCfbd:
    def test_zero_cfbd_calls_when_cache_present(self, tmp_path, monkeypatch):
        p = str(tmp_path / 'cache.json')
        _write_cache(p)
        monkeypatch.setattr(upd, 'SCHEDULE_CACHE_PATH', p)
        monkeypatch.setattr(upd, 'NCAAF_BACKFILL', False)
        monkeypatch.setattr(upd, '_cfbd_paused', False)
        monkeypatch.setattr(upd, '_cfbd_call_count', 0)
        monkeypatch.setattr(upd, 'SA_JSON', '{"type":"service_account"}')
        monkeypatch.setattr(upd, '_fetch_scores_espn', lambda g: {})
        monkeypatch.setattr(upd, 'update_freshness', lambda *a, **kw: None)

        upd.update_ncaaf_results()
        assert upd._cfbd_call_count == 0

    def test_cfbd_called_on_backfill(self, tmp_path, monkeypatch):
        p = str(tmp_path / 'cache.json')
        _write_cache(p)
        monkeypatch.setattr(upd, 'SCHEDULE_CACHE_PATH', p)
        monkeypatch.setattr(upd, 'NCAAF_BACKFILL', True)
        monkeypatch.setattr(upd, '_cfbd_paused', False)
        monkeypatch.setattr(upd, '_cfbd_call_count', 0)
        monkeypatch.setattr(upd, 'SA_JSON', '{"type":"service_account"}')
        fetch_called = []
        monkeypatch.setattr(upd, 'fetch_completed_games',
                            lambda: fetch_called.append('cfbd') or ([], [], False))
        monkeypatch.setattr(upd, 'update_freshness', lambda *a, **kw: None)
        monkeypatch.setattr(upd, '_write_scores_to_firestore', lambda g: None)

        upd.update_ncaaf_results()
        assert 'cfbd' in fetch_called

    def test_falls_back_to_cfbd_when_no_cache(self, tmp_path, monkeypatch):
        monkeypatch.setattr(upd, 'SCHEDULE_CACHE_PATH', str(tmp_path / 'missing.json'))
        monkeypatch.setattr(upd, 'NCAAF_BACKFILL', False)
        monkeypatch.setattr(upd, '_cfbd_paused', False)
        monkeypatch.setattr(upd, '_cfbd_call_count', 0)
        monkeypatch.setattr(upd, 'SA_JSON', '{"type":"service_account"}')
        fetch_called = []
        monkeypatch.setattr(upd, 'fetch_completed_games',
                            lambda: fetch_called.append('cfbd') or ([], [], False))
        monkeypatch.setattr(upd, 'update_freshness', lambda *a, **kw: None)
        monkeypatch.setattr(upd, '_write_scores_to_firestore', lambda g: None)

        upd.update_ncaaf_results()
        assert 'cfbd' in fetch_called

    def test_espn_scores_written_to_firestore(self, tmp_path, monkeypatch):
        p = str(tmp_path / 'cache.json')
        _write_cache(p)
        monkeypatch.setattr(upd, 'SCHEDULE_CACHE_PATH', p)
        monkeypatch.setattr(upd, 'NCAAF_BACKFILL', False)
        monkeypatch.setattr(upd, '_cfbd_paused', False)
        monkeypatch.setattr(upd, '_cfbd_call_count', 0)
        monkeypatch.setattr(upd, 'SA_JSON', '{"type":"service_account"}')
        monkeypatch.setattr(upd, '_fetch_scores_espn',
                            lambda g: {42: {'homeScore': 35, 'awayScore': 28}})
        monkeypatch.setattr(upd, 'update_freshness', lambda *a, **kw: None)
        written = []
        monkeypatch.setattr(upd, '_write_scores_to_firestore', written.append)

        upd.update_ncaaf_results()

        assert len(written) == 1
        assert written[0][0] == {'gameId': 42, 'homeScore': 35, 'awayScore': 28}
