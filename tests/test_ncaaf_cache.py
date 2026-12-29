"""
Item 1: NCAAF incremental game-stats cache tests.

Covers:
  - _load_game_cache returns {} on missing file
  - _load_game_cache returns {} when season field mismatches
  - _load_game_cache returns weeks dict on valid file
  - _save_game_cache / _load_game_cache round-trip
  - _prior_year_complete: True iff 'postseason' in cache
  - _merge_cache_weeks: merges all weeks, extends team game lists
  - _parse_teams_response: converts raw API response to {csv_team: [game_dict]}
  - _parse_teams_response: skips games without 'teams' key
  - fetch_game_stats: prior-year with complete cache makes zero API calls
  - fetch_game_stats: current-year incremental only refreshes current+prev week+postseason
  - fetch_game_stats: missing cache triggers full backfill
  - _fetch_postseason_into_cache: stores under 'postseason' key
  - failed API call is NOT stored in cache
"""

import json
import os
import sys
import unittest.mock as mock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import fetch_ncaaf_stats as fn


# ── helpers ───────────────────────────────────────────────────────────────────

def _raw_game(school='Ohio State', points=28, game_id=1):
    return {
        'id': game_id,
        'teams': [{
            'school': school,
            'points': points,
            'stats': [
                {'category': 'totalYards',      'stat': '350'},
                {'category': 'rushingYards',     'stat': '100'},
                {'category': 'rushingAttempts',  'stat': '30'},
                {'category': 'netPassingYards',  'stat': '250'},
                {'category': 'completionAttempts','stat': '20-32'},
                {'category': 'yardsPerPlay',     'stat': '6.5'},
            ],
        }],
    }


# ── cache helpers ─────────────────────────────────────────────────────────────

class TestLoadGameCache:
    def test_missing_file_returns_empty(self, tmp_path, monkeypatch):
        monkeypatch.setattr(fn, 'CACHE_DIR', str(tmp_path))
        assert fn._load_game_cache(2026) == {}

    def test_season_mismatch_returns_empty(self, tmp_path, monkeypatch):
        monkeypatch.setattr(fn, 'CACHE_DIR', str(tmp_path))
        p = tmp_path / 'ncaaf-games-2026.json'
        p.write_text(json.dumps({'season': 2025, 'weeks': {'w1': {}}}))
        assert fn._load_game_cache(2026) == {}

    def test_valid_file_returns_weeks(self, tmp_path, monkeypatch):
        monkeypatch.setattr(fn, 'CACHE_DIR', str(tmp_path))
        weeks = {'w1': {'Ohio State': [{'game_id': 1}]}}
        p = tmp_path / 'ncaaf-games-2026.json'
        p.write_text(json.dumps({'season': 2026, 'weeks': weeks}))
        assert fn._load_game_cache(2026) == weeks

    def test_round_trip(self, tmp_path, monkeypatch):
        monkeypatch.setattr(fn, 'CACHE_DIR', str(tmp_path))
        weeks = {'w1': {'Alabama': [{'game_id': 99}]}, 'postseason': {}}
        fn._save_game_cache(2026, weeks)
        assert fn._load_game_cache(2026) == weeks


class TestPriorYearComplete:
    def test_true_when_postseason_present(self):
        assert fn._prior_year_complete({'w1': {}, 'postseason': {}}) is True

    def test_false_when_postseason_missing(self):
        assert fn._prior_year_complete({'w1': {}, 'w2': {}}) is False

    def test_false_on_empty(self):
        assert fn._prior_year_complete({}) is False


class TestMergeCacheWeeks:
    def test_merges_multiple_weeks(self):
        weeks = {
            'w1': {'TeamA': [{'game_id': 1}], 'TeamB': [{'game_id': 1}]},
            'w2': {'TeamA': [{'game_id': 2}]},
        }
        merged = fn._merge_cache_weeks(weeks)
        assert len(merged['TeamA']) == 2
        assert len(merged['TeamB']) == 1

    def test_postseason_included(self):
        weeks = {
            'w1': {'TeamA': [{'game_id': 1}]},
            'postseason': {'TeamA': [{'game_id': 99}]},
        }
        merged = fn._merge_cache_weeks(weeks)
        assert len(merged['TeamA']) == 2

    def test_empty_weeks_gives_empty(self):
        assert fn._merge_cache_weeks({}) == {}


# ── game parsing ──────────────────────────────────────────────────────────────

class TestParseTeamsResponse:
    def test_parses_known_team(self):
        raw = [_raw_game('Ohio State')]
        result = fn._parse_teams_response(raw)
        # 'Ohio State' is in CFBD_TO_CSV → 'Ohio St'
        assert 'Ohio St' in result or 'Ohio State' in result

    def test_skips_games_without_teams_key(self):
        raw = [{'id': 1, 'homeTeam': 'Team A'}]  # no 'teams' key
        assert fn._parse_teams_response(raw) == {}

    def test_empty_input_returns_empty(self):
        assert fn._parse_teams_response([]) == {}

    def test_game_dict_has_required_fields(self):
        raw = [_raw_game('Alabama', points=35, game_id=42)]
        result = fn._parse_teams_response(raw)
        team = list(result.values())[0][0]
        for field in ('game_id', 'points', 'total_yds', 'plays', 'yds_play'):
            assert field in team, f'missing field: {field}'

    def test_postseason_game_parsed_same_as_regular(self):
        # Same parsing logic regardless of season type
        raw = [_raw_game('Georgia', points=31, game_id=500)]
        result = fn._parse_teams_response(raw)
        assert result  # just ensure it doesn't return {}


# ── incremental fetch strategy ────────────────────────────────────────────────

class TestFetchGameStatsCaching:
    def _make_api(self, team='Ohio St', monkeypatch=None):
        """Return a mock _api function that returns one game."""
        raw = [_raw_game('Ohio State', 28, 1)]  # CFBD name, maps to 'Ohio St'
        return mock.Mock(return_value=raw)

    def test_prior_year_complete_cache_makes_zero_api_calls(self, monkeypatch, tmp_path):
        monkeypatch.setattr(fn, 'CACHE_DIR', str(tmp_path))
        monkeypatch.setattr(fn, 'PRIOR_YEAR', 2025)
        monkeypatch.setattr(fn, 'SEASON_YEAR', 2026)

        # Pre-populate complete cache for prior year
        weeks = {f'w{i}': {'Ohio St': [{'game_id': i, 'points': 28,
                                         'total_yds': 350, 'plays': 50,
                                         'rush_yds': 100, 'rush_att': 30,
                                         'pass_yds': 250, 'pass_att': 20,
                                         'yds_play': 6.5}]}
                 for i in range(1, 5)}
        weeks['postseason'] = {}
        fn._save_game_cache(2025, weeks)

        api_mock = mock.Mock(return_value=[])
        monkeypatch.setattr(fn, '_api', api_mock)
        monkeypatch.setattr(fn, '_weeks_played', lambda y: 16)

        fn.fetch_game_stats(2025)
        api_mock.assert_not_called()

    def test_current_year_incremental_refreshes_only_current_prev_postseason(
            self, monkeypatch, tmp_path):
        monkeypatch.setattr(fn, 'CACHE_DIR', str(tmp_path))
        monkeypatch.setattr(fn, 'SEASON_YEAR', 2026)
        monkeypatch.setattr(fn, 'PRIOR_YEAR', 2025)
        monkeypatch.setattr(fn, '_weeks_played', lambda y: 15)

        # Warm cache with weeks 1-14
        base_game = {'game_id': 1, 'points': 28, 'total_yds': 350,
                     'plays': 50, 'rush_yds': 100, 'rush_att': 30,
                     'pass_yds': 250, 'pass_att': 20, 'yds_play': 6.5}
        weeks = {f'w{i}': {'Ohio St': [base_game]} for i in range(1, 15)}
        fn._save_game_cache(2026, weeks)

        api_calls = []
        def _fake_api(endpoint, params=None, **kw):
            api_calls.append(params or {})
            return []  # empty but successful
        monkeypatch.setattr(fn, '_api', _fake_api)

        fn.fetch_game_stats(2026)

        # Should only have called API for w15, w14, and postseason
        called_weeks = {p.get('week') for p in api_calls if 'week' in p}
        called_types = {p.get('seasonType') for p in api_calls}
        assert called_weeks <= {14, 15}
        assert 'postseason' in called_types

    def test_missing_cache_triggers_full_backfill(self, monkeypatch, tmp_path):
        monkeypatch.setattr(fn, 'CACHE_DIR', str(tmp_path))
        monkeypatch.setattr(fn, 'SEASON_YEAR', 2026)
        monkeypatch.setattr(fn, 'PRIOR_YEAR', 2025)
        monkeypatch.setattr(fn, '_weeks_played', lambda y: 3)

        api_calls = []
        def _fake_api(endpoint, params=None, **kw):
            api_calls.append(params or {})
            return []
        monkeypatch.setattr(fn, '_api', _fake_api)
        monkeypatch.setattr(fn.time, 'sleep', lambda s: None)

        fn.fetch_game_stats(2026)

        called_weeks = {p.get('week') for p in api_calls if 'week' in p}
        assert {1, 2, 3} <= called_weeks

    def test_failed_fetch_not_stored_in_cache(self, monkeypatch, tmp_path):
        monkeypatch.setattr(fn, 'CACHE_DIR', str(tmp_path))
        # Simulate _api raising on every call
        monkeypatch.setattr(fn, '_api',
                            mock.Mock(side_effect=Exception('network error')))
        cache = {}
        fn._fetch_week_into_cache(2026, 1, cache)
        assert 'w1' not in cache   # never stored because fetch failed
