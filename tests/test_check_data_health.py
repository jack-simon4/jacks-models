"""
Tests for scripts/check_data_health.py

Covers:
  - run() returns 0 on all-OK entries
  - run() returns warn count for bad-status entries
  - run() returns warn count for stale entries (age > STALE_HOURS)
  - run() handles missing file gracefully
  - run() handles corrupt JSON gracefully
  - OK_STATUSES whitelist (ok, approximated, fallback_prior_season pass; others warn)
  - data-health.json written by run() with correct structure
  - MLB off-season suppression: stale MLB keys do not degrade during Nov 15–Feb 15
  - is_mlb_offseason() boundary dates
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


class TestDataHealthJson:
    """run() writes data-health.json when health_output_path is provided."""

    def test_writes_health_json_on_ok(self, tmp_path):
        fp = _write_freshness(str(tmp_path), {
            'nba_stats': {'status': 'ok', 'rows': 30, 'timestamp': _ts(1)},
        })
        out = str(tmp_path / 'data-health.json')
        check_data_health.run(fp, health_output_path=out)
        with open(out) as f:
            h = json.load(f)
        assert h['degraded'] is False
        assert h['reasons'] == []
        assert 'nba_stats' in h['entries']

    def test_degraded_true_in_health_json_when_stale(self, tmp_path):
        fp = _write_freshness(str(tmp_path), {
            'nba_stats': {'status': 'ok', 'rows': 30,
                          'timestamp': _ts(check_data_health.STALE_HOURS + 1)},
        })
        out = str(tmp_path / 'data-health.json')
        check_data_health.run(fp, health_output_path=out)
        with open(out) as f:
            h = json.load(f)
        assert h['degraded'] is True
        assert len(h['reasons']) == 1

    def test_entries_contain_stale_flag(self, tmp_path):
        fp = _write_freshness(str(tmp_path), {
            'nba_stats': {'status': 'ok', 'rows': 30,
                          'timestamp': _ts(check_data_health.STALE_HOURS + 2)},
        })
        out = str(tmp_path / 'data-health.json')
        check_data_health.run(fp, health_output_path=out)
        with open(out) as f:
            h = json.load(f)
        assert h['entries']['nba_stats']['stale'] is True

    def test_no_output_when_path_is_none(self, tmp_path):
        fp = _write_freshness(str(tmp_path), {
            'nba_stats': {'status': 'ok', 'rows': 30, 'timestamp': _ts(1)},
        })
        check_data_health.run(fp, health_output_path=None)
        assert not os.path.exists(str(tmp_path / 'data-health.json'))


class TestMlbOffseason:
    """MLB keys are exempt from the degraded/stale calc during the off-season."""

    def test_mlb_stale_in_offseason_does_not_warn(self, tmp_path):
        fp = _write_freshness(str(tmp_path), {
            'mlb_stats': {'status': 'ok', 'rows': 30,
                          'timestamp': _ts(check_data_health.STALE_HOURS + 2)},
        })
        # Patch now to a date in MLB off-season (December)
        import unittest.mock as mock
        dec = datetime(2025, 12, 15, tzinfo=timezone.utc)
        with mock.patch('check_data_health.is_mlb_offseason', return_value=True):
            warnings = check_data_health.run(fp)
        assert warnings == 0

    def test_mlb_stale_in_season_warns(self, tmp_path):
        fp = _write_freshness(str(tmp_path), {
            'mlb_stats': {'status': 'ok', 'rows': 30,
                          'timestamp': _ts(check_data_health.STALE_HOURS + 2)},
        })
        import unittest.mock as mock
        with mock.patch('check_data_health.is_mlb_offseason', return_value=False):
            warnings = check_data_health.run(fp)
        assert warnings == 1

    def test_non_mlb_key_still_warns_in_offseason(self, tmp_path):
        fp = _write_freshness(str(tmp_path), {
            'nba_stats': {'status': 'ok', 'rows': 30,
                          'timestamp': _ts(check_data_health.STALE_HOURS + 2)},
        })
        import unittest.mock as mock
        with mock.patch('check_data_health.is_mlb_offseason', return_value=True):
            warnings = check_data_health.run(fp)
        assert warnings == 1


class TestIsMlbOffseason:
    """Boundary-condition tests for is_mlb_offseason()."""

    @pytest.mark.parametrize('month,day,expected', [
        (11, 14, False),   # Nov 14 — in-season
        (11, 15, True),    # Nov 15 — first day off-season
        (12, 1,  True),
        (1,  1,  True),
        (2,  15, True),    # Feb 15 — last day off-season
        (2,  16, False),   # Feb 16 — back in-season
        (3,  1,  False),
        (7,  4,  False),
    ])
    def test_boundary(self, month, day, expected):
        year = 2026 if month <= 7 else 2025
        dt   = datetime(year, month, day, tzinfo=timezone.utc)
        assert check_data_health.is_mlb_offseason(dt) == expected
