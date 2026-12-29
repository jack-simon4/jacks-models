"""
Item 5: report_nba_totals.py tests.

Covers:
  - compute_report filters out games without actual scores
  - compute_report filters out games older than the cutoff (30-day window)
  - compute_report overall stats are correct (avg totals, margins, MAE)
  - home_fav group includes only games with vegasSpread > 0
  - home_dog group includes only games with vegasSpread < 0
  - no_line group includes games with null/zero vegasSpread
  - returns None overall when no completed games qualify
"""

import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import report_nba_totals as rt


# ── test fixtures ──────────────────────────────────────────────────────────────

_NOW = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)
_CUTOFF = _NOW - timedelta(days=30)


def _game(pred_home=110.0, pred_away=100.0,
          actual_home=115, actual_away=105,
          game_time=None, vegas_spread=None):
    """Build a minimal pick dict."""
    if game_time is None:
        # 10 days ago — well within 30-day window
        dt = _NOW - timedelta(days=10)
        game_time = dt.strftime('%Y-%m-%dT%H:%M:%SZ')
    return {
        'predictedHomeScore': pred_home,
        'predictedAwayScore': pred_away,
        'actualHomeScore':    actual_home,
        'actualAwayScore':    actual_away,
        'gameTime':           game_time,
        'vegasSpread':        vegas_spread,
    }


def _old_game(**kwargs):
    """Return a game dated 60 days ago (outside the 30-day window)."""
    dt = _NOW - timedelta(days=60)
    return _game(game_time=dt.strftime('%Y-%m-%dT%H:%M:%SZ'), **kwargs)


# ── compute_report ─────────────────────────────────────────────────────────────

class TestComputeReport:

    def test_filters_games_without_actuals(self):
        picks = [
            _game(actual_home=115, actual_away=105),   # has actuals ✓
            {**_game(), 'actualHomeScore': None, 'actualAwayScore': None},  # no actuals
        ]
        report = rt.compute_report(picks, _CUTOFF)
        assert report['overall']['n'] == 1

    def test_filters_games_older_than_cutoff(self):
        picks = [
            _game(),           # 10 days ago — in window ✓
            _old_game(),       # 60 days ago — out of window ✗
        ]
        report = rt.compute_report(picks, _CUTOFF)
        assert report['overall']['n'] == 1

    def test_overall_avg_total_correct(self):
        # pred totals: 110+100=210, 120+110=230 → avg=220
        # actual totals: 115+105=220, 125+115=240 → avg=230
        picks = [
            _game(pred_home=110, pred_away=100, actual_home=115, actual_away=105),
            _game(pred_home=120, pred_away=110, actual_home=125, actual_away=115),
        ]
        report = rt.compute_report(picks, _CUTOFF)
        s = report['overall']
        assert s['avg_pred_total']   == 220.0
        assert s['avg_actual_total'] == 230.0

    def test_overall_mae_total_correct(self):
        # pred=210, actual=220 → |error|=10
        # pred=230, actual=240 → |error|=10
        # MAE = 10
        picks = [
            _game(pred_home=110, pred_away=100, actual_home=115, actual_away=105),
            _game(pred_home=120, pred_away=110, actual_home=125, actual_away=115),
        ]
        report = rt.compute_report(picks, _CUTOFF)
        assert report['overall']['mae_total'] == 10.0

    def test_overall_avg_margin_correct(self):
        # pred margins: 110-100=10, 120-110=10 → avg=10
        # actual margins: 115-105=10, 125-115=10 → avg=10
        picks = [
            _game(pred_home=110, pred_away=100, actual_home=115, actual_away=105),
            _game(pred_home=120, pred_away=110, actual_home=125, actual_away=115),
        ]
        report = rt.compute_report(picks, _CUTOFF)
        s = report['overall']
        assert s['avg_pred_margin']   == 10.0
        assert s['avg_actual_margin'] == 10.0

    def test_home_fav_includes_positive_spread(self):
        picks = [
            _game(vegas_spread=5.0),   # home fav ✓
            _game(vegas_spread=-3.0),  # home dog ✗
            _game(vegas_spread=None),  # no line ✗
        ]
        report = rt.compute_report(picks, _CUTOFF)
        assert report['home_fav']['n'] == 1
        assert report['home_dog']['n'] == 1
        assert report['no_line']['n']  == 1

    def test_home_dog_includes_negative_spread(self):
        picks = [_game(vegas_spread=-7.0)]
        report = rt.compute_report(picks, _CUTOFF)
        assert report['home_dog'] is not None
        assert report['home_dog']['n'] == 1
        assert report['home_fav'] is None

    def test_no_line_includes_null_spread(self):
        picks = [_game(vegas_spread=None)]
        report = rt.compute_report(picks, _CUTOFF)
        assert report['no_line'] is not None
        assert report['no_line']['n'] == 1

    def test_returns_none_overall_when_no_games_qualify(self):
        picks = [_old_game()]   # all outside window
        report = rt.compute_report(picks, _CUTOFF)
        assert report['overall'] is None
        assert report['home_fav'] is None
        assert report['home_dog'] is None
        assert report['no_line'] is None

    def test_empty_picks_gives_none_overall(self):
        report = rt.compute_report([], _CUTOFF)
        assert report['overall'] is None
