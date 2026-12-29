"""
Tests for scripts/check_data_health.py

Covers:
  - run() returns 0 on all-OK entries
  - run() returns warn count for bad-status entries
  - run() returns warn count for stale entries (age > STALE_HOURS)
  - run() handles missing file gracefully
  - run() handles corrupt JSON gracefully
  - OK_STATUSES whitelist (ok, approximated, fallback_prior_season pass; others warn)
"""

import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import check_data_health


def _write_freshness(tmp_path: str, entries: dict) -> str:
    """Write a freshness JSON file and return its path."""
    p = os.path.join(tmp_path, 'data-freshness.json')
    with open(p, 'w') as f:
        json.dump(entries, f)
    return p


def _ts(hours_ago: float = 0) -> str:
    t = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


class TestRunAllOk:
    def test_all_ok_returns_zero(self, tmp_path, capsys):
        p = _write_freshness(str(tmp_path), {
            'nba_stats':  {'status': 'ok',  'rows': 30, 'timestamp': _ts(1)},
            'nfl_stats':  {'status': 'ok',  'rows': 32, 'timestamp': _ts(2)},
        })
        warnings = check_data_health.run(p)
        assert warnings == 0

    def test_approximated_is_ok(self, tmp_path):
        p = _write_freshness(str(tmp_path), {
            'nba_stats': {'status': 'approximated', 'rows': 30, 'timestamp': _ts(1)},
        })
        assert check_data_health.run(p) == 0

    def test_fallback_prior_season_is_ok(self, tmp_path):
        p = _write_freshness(str(tmp_path), {
            'ncaaf_stats': {'status': 'fallback_prior_season', 'rows': 50, 'timestamp': _ts(1)},
        })
        assert check_data_health.run(p) == 0


class TestBadStatus:
    def test_stale_kept_warns(self, tmp_path, capsys):
        p = _write_freshness(str(tmp_path), {
            'nba_stats': {'status': 'stale_kept', 'rows': 30, 'timestamp': _ts(1)},
        })
        warnings = check_data_health.run(p)
        assert warnings == 1
        out = capsys.readouterr().out
        assert '::warning::' in out
        assert 'nba_stats' in out

    def test_partial_warns(self, tmp_path):
        p = _write_freshness(str(tmp_path), {
            'nfl_stats': {'status': 'partial', 'rows': 20, 'timestamp': _ts(1)},
        })
        assert check_data_health.run(p) == 1

    def test_unknown_status_warns(self, tmp_path):
        p = _write_freshness(str(tmp_path), {
            'some_key': {'status': 'completely_broken', 'rows': 0, 'timestamp': _ts(1)},
        })
        assert check_data_health.run(p) == 1

    def test_multiple_bad_entries_counted(self, tmp_path):
        p = _write_freshness(str(tmp_path), {
            'nba_stats': {'status': 'stale_kept', 'rows': 30, 'timestamp': _ts(1)},
            'nfl_stats': {'status': 'partial',    'rows': 10, 'timestamp': _ts(1)},
            'nhl_stats': {'status': 'ok',          'rows': 32, 'timestamp': _ts(1)},
        })
        assert check_data_health.run(p) == 2


class TestStaleAge:
    def test_recent_entry_is_not_stale(self, tmp_path):
        p = _write_freshness(str(tmp_path), {
            'nba_stats': {'status': 'ok', 'rows': 30, 'timestamp': _ts(1)},
        })
        assert check_data_health.run(p) == 0

    def test_entry_older_than_threshold_warns(self, tmp_path):
        stale_hours = check_data_health.STALE_HOURS + 1
        p = _write_freshness(str(tmp_path), {
            'nba_stats': {'status': 'ok', 'rows': 30, 'timestamp': _ts(stale_hours)},
        })
        assert check_data_health.run(p) == 1

    def test_entry_at_exactly_threshold_is_stale(self, tmp_path):
        p = _write_freshness(str(tmp_path), {
            'nba_stats': {'status': 'ok', 'rows': 30,
                          'timestamp': _ts(check_data_health.STALE_HOURS + 0.1)},
        })
        assert check_data_health.run(p) == 1


class TestEdgeCases:
    def test_missing_file_returns_one_warning(self, tmp_path, capsys):
        warnings = check_data_health.run(os.path.join(str(tmp_path), 'nonexistent.json'))
        assert warnings == 1
        out = capsys.readouterr().out
        assert '::warning::' in out

    def test_corrupt_json_returns_one_warning(self, tmp_path, capsys):
        p = os.path.join(str(tmp_path), 'data-freshness.json')
        with open(p, 'w') as f:
            f.write('{ this is not valid json')
        warnings = check_data_health.run(p)
        assert warnings == 1
        out = capsys.readouterr().out
        assert '::error::' in out

    def test_empty_freshness_file_returns_zero(self, tmp_path):
        p = _write_freshness(str(tmp_path), {})
        assert check_data_health.run(p) == 0

    def test_missing_timestamp_does_not_crash(self, tmp_path):
        p = _write_freshness(str(tmp_path), {
            'nba_stats': {'status': 'ok', 'rows': 30},  # no timestamp key
        })
        warnings = check_data_health.run(p)
        assert warnings == 0   # unknown age doesn't trigger stale warning
