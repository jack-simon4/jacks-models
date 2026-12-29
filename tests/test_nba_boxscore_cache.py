"""
Step 12 / Item 4: NBA incremental box-score cache tests.

Covers:
  - _load_cache returns empty dict when file missing
  - _load_cache returns empty dict on corrupt JSON
  - _load_cache returns stored data when file has correct season
  - _load_cache returns empty dict when season field mismatches (auto-reset)
  - _save_cache writes data to disk and _load_cache reads it back
  - aggregate_stats uses cache hit and skips fetch_box_score
  - aggregate_stats calls fetch_box_score for cache miss and stores result
  - aggregate_stats updates cache dict in-place (caller gets updated cache)
  - aggregate_stats never stores a failed (None) fetch in cache
  - aggregate_stats returns failure count as second element of tuple
  - main() aborts without overwriting CSV when >5% box scores fail
  - main() aborts without overwriting CSV when <30 teams result
"""

import json
import os
import sys
import unittest.mock as mock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import fetch_nba_stats


# ── cache helpers ─────────────────────────────────────────────────────────────

class TestLoadCache:
    def test_returns_empty_when_file_missing(self, tmp_path, monkeypatch):
        monkeypatch.setattr(fetch_nba_stats, 'CACHE_PATH',
                            str(tmp_path / 'nba-boxscore-cache.json'))
        assert fetch_nba_stats._load_cache() == {}

    def test_returns_empty_on_corrupt_json(self, tmp_path, monkeypatch):
        p = tmp_path / 'nba-boxscore-cache.json'
        p.write_text('{ not valid json')
        monkeypatch.setattr(fetch_nba_stats, 'CACHE_PATH', str(p))
        assert fetch_nba_stats._load_cache() == {}

    def test_returns_stored_data_for_current_season(self, tmp_path, monkeypatch):
        p = tmp_path / 'nba-boxscore-cache.json'
        season = fetch_nba_stats._current_season()
        games = {'game123': [{'name': 'Boston Celtics', 'pts': 110}]}
        p.write_text(json.dumps({'season': season, 'games': games}))
        monkeypatch.setattr(fetch_nba_stats, 'CACHE_PATH', str(p))
        assert fetch_nba_stats._load_cache() == games

    def test_returns_empty_when_season_mismatches(self, tmp_path, monkeypatch):
        p = tmp_path / 'nba-boxscore-cache.json'
        old_season = fetch_nba_stats._current_season() - 1
        games = {'game123': [{'name': 'Boston Celtics', 'pts': 110}]}
        p.write_text(json.dumps({'season': old_season, 'games': games}))
        monkeypatch.setattr(fetch_nba_stats, 'CACHE_PATH', str(p))
        assert fetch_nba_stats._load_cache() == {}


class TestSaveCache:
    def test_round_trip(self, tmp_path, monkeypatch):
        p = tmp_path / 'nba-boxscore-cache.json'
        monkeypatch.setattr(fetch_nba_stats, 'CACHE_PATH', str(p))
        data = {'abc': [{'name': 'LA Lakers', 'pts': 120}]}
        fetch_nba_stats._save_cache(data)
        assert fetch_nba_stats._load_cache() == data

    def test_save_error_is_non_fatal(self, monkeypatch, capsys):
        monkeypatch.setattr(fetch_nba_stats, 'CACHE_PATH', '/no/such/dir/x.json')
        fetch_nba_stats._save_cache({'k': 'v'})   # should not raise
        assert 'non-fatal' in capsys.readouterr().out


# ── aggregate_stats cache integration ────────────────────────────────────────

def _make_box(name_a='Team A', name_b='Team B') -> list:
    return [
        {'name': name_a, 'abbrev': 'TA', 'pts': 100, 'fga': 90, 'oreb': 10, 'to': 15,
         'fta': 20, 'is_home': True},
        {'name': name_b, 'abbrev': 'TB', 'pts': 95, 'fga': 85, 'oreb': 8, 'to': 12,
         'fta': 18, 'is_home': False},
    ]


class TestAggregateStatsCache:
    def test_cache_hit_skips_fetch(self, monkeypatch):
        fetch_calls = []
        monkeypatch.setattr(fetch_nba_stats, 'fetch_box_score',
                            lambda gid: fetch_calls.append(gid) or _make_box())

        cache = {'g1': _make_box()}   # g1 already cached
        fetch_nba_stats.aggregate_stats([('g1', '20261022', 'STATUS_FINAL')], cache)
        assert 'g1' not in fetch_calls   # fetch was NOT called for the cache hit

    def test_cache_miss_calls_fetch(self, monkeypatch):
        fetch_calls = []
        monkeypatch.setattr(fetch_nba_stats, 'fetch_box_score',
                            lambda gid: fetch_calls.append(gid) or _make_box())

        cache = {}
        fetch_nba_stats.aggregate_stats([('g2', '20261022', 'STATUS_FINAL')], cache)
        assert 'g2' in fetch_calls

    def test_new_game_stored_in_cache(self, monkeypatch):
        monkeypatch.setattr(fetch_nba_stats, 'fetch_box_score',
                            lambda gid: _make_box())

        cache = {}
        fetch_nba_stats.aggregate_stats([('g3', '20261022', 'STATUS_FINAL')], cache)
        assert 'g3' in cache

    def test_cache_hit_produces_same_stats_as_fresh_fetch(self, monkeypatch):
        box = _make_box('Boston Celtics', 'LA Lakers')
        monkeypatch.setattr(fetch_nba_stats, 'fetch_box_score', lambda gid: box)

        game_ids = [('g4', '20261022', 'STATUS_FINAL')]

        # First run: populates cache
        cache = {}
        result_fresh, _ = fetch_nba_stats.aggregate_stats(game_ids, cache)

        # Second run: uses cache (fetch_box_score patched to blow up)
        monkeypatch.setattr(fetch_nba_stats, 'fetch_box_score',
                            lambda gid: (_ for _ in ()).throw(RuntimeError('should not call')))
        result_cached, _ = fetch_nba_stats.aggregate_stats(game_ids, cache)

        assert set(result_fresh.keys()) == set(result_cached.keys())

    def test_no_sleep_on_cache_hit(self, monkeypatch):
        monkeypatch.setattr(fetch_nba_stats, 'fetch_box_score', lambda gid: _make_box())
        sleep_calls = []
        monkeypatch.setattr(fetch_nba_stats.time, 'sleep', lambda s: sleep_calls.append(s))

        # Warm cache for g5
        cache = {'g5': _make_box()}
        fetch_nba_stats.aggregate_stats([('g5', '20261022', 'STATUS_FINAL')], cache)
        assert sleep_calls == []   # no sleep on pure cache hit

    def test_failed_fetch_not_stored_in_cache(self, monkeypatch):
        monkeypatch.setattr(fetch_nba_stats, 'fetch_box_score', lambda gid: None)
        monkeypatch.setattr(fetch_nba_stats.time, 'sleep', lambda s: None)

        cache = {}
        fetch_nba_stats.aggregate_stats([('gfail', '20261022', 'STATUS_FINAL')], cache)
        assert 'gfail' not in cache   # failed fetch must never be cached

    def test_failure_count_returned_as_second_element(self, monkeypatch):
        monkeypatch.setattr(fetch_nba_stats, 'fetch_box_score', lambda gid: None)
        monkeypatch.setattr(fetch_nba_stats.time, 'sleep', lambda s: None)

        _, failures = fetch_nba_stats.aggregate_stats(
            [('ga', '20261022', 'STATUS_FINAL'),
             ('gb', '20261023', 'STATUS_FINAL')], {})
        assert failures == 2   # both fetches failed


# ── main() abort guards ───────────────────────────────────────────────────────

def _run_main(monkeypatch, game_ids, team_data, failures):
    """Run main() with fetch_game_ids, aggregate_stats, and I/O fully mocked."""
    monkeypatch.setattr(fetch_nba_stats, 'fetch_game_ids', lambda dates: game_ids)
    monkeypatch.setattr(fetch_nba_stats, 'aggregate_stats',
                        lambda gids, cache: (team_data, failures))
    monkeypatch.setattr(fetch_nba_stats, '_load_cache', lambda: {})
    monkeypatch.setattr(fetch_nba_stats, '_save_cache', lambda c: None)
    monkeypatch.setattr(fetch_nba_stats, 'check_row_regression', lambda k, n: True)

    freshness_calls = []
    monkeypatch.setattr(fetch_nba_stats, 'update_freshness',
                        lambda *a, **kw: freshness_calls.append((a, kw)))
    monkeypatch.setattr(fetch_nba_stats.time, 'sleep', lambda s: None)

    return freshness_calls


class TestMainAbortGuards:
    def test_abort_on_high_failure_rate(self, monkeypatch):
        from collections import defaultdict
        # 10 game_ids, 2 failures → 20% failure rate (> 5%)
        game_ids = [(f'g{i}', '20261022', 'STATUS_FINAL') for i in range(10)]
        team_data = defaultdict(lambda: {})

        freshness = _run_main(monkeypatch, game_ids, team_data, failures=2)

        with pytest.raises(SystemExit) as exc:
            fetch_nba_stats.main()

        assert exc.value.code == 1
        assert any(kw.get('status') == 'stale_kept' for _, kw in freshness)

    def test_abort_on_fewer_than_30_teams(self, monkeypatch):
        from collections import defaultdict
        # Build minimal team_data with only 2 teams
        def _make_agg():
            agg = defaultdict(float)
            agg['games'] = 5
            agg['pts'] = agg['fga'] = agg['oreb'] = agg['to'] = agg['fta'] = 1.0
            agg['opp_pts'] = agg['opp_fga'] = agg['opp_oreb'] = agg['opp_to'] = agg['opp_fta'] = 1.0
            return agg
        team_data = {
            'Boston Celtics': {'all': _make_agg(), 'home': _make_agg(),
                               'away': _make_agg(), 'last3': _make_agg()},
            'LA Lakers':      {'all': _make_agg(), 'home': _make_agg(),
                               'away': _make_agg(), 'last3': _make_agg()},
        }
        game_ids = [('g1', '20261022', 'STATUS_FINAL')]

        freshness = _run_main(monkeypatch, game_ids, team_data, failures=0)

        with pytest.raises(SystemExit) as exc:
            fetch_nba_stats.main()

        assert exc.value.code == 1
        assert any(kw.get('status') == 'stale_kept' for _, kw in freshness)
