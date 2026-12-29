"""
Step 15: NBA total (over/under) report tests.

Covers:
  - build_report: modelTotal = predictedHome + predictedAway
  - build_report: totalEdge = modelTotal - vegasTotal
  - build_report: totalPick "over" when model > Vegas
  - build_report: totalPick "under" when model < Vegas
  - build_report: totalPick null when |edge| < threshold
  - build_report: totalPick null when vegasTotal is unavailable
  - build_report: result "over" / "under" / "push" for completed games
  - build_report: accuracy block computed from completed games
  - build_report: accuracy None when no completed games
  - build_report: games sorted by |totalEdge| descending
  - _pick_date: parses ISO-8601 gameTime correctly
  - _pick_date: returns empty string on invalid/missing input
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import generate_nba_total_report as nr


# ── helpers ───────────────────────────────────────────────────────────────────

def _pick(home_pred, away_pred, home_actual=None, away_actual=None,
          home_team='BOS', away_team='NYK',
          game_time='2026-12-15T17:30:00Z'):
    p = {
        'homeTeam':           home_team,
        'awayTeam':           away_team,
        'gameTime':           game_time,
        'predictedHomeScore': home_pred,
        'predictedAwayScore': away_pred,
        'actualHomeScore':    home_actual,
        'actualAwayScore':    away_actual,
    }
    return p


def _totals(home_team='BOS', away_team='NYK', ou=220.5):
    return {f'{home_team}|{away_team}': ou}


# ── _pick_date ─────────────────────────────────────────────────────────────────

class TestPickDate:
    def test_parses_iso_z(self):
        assert nr._pick_date('2026-12-15T17:30:00Z') == '20261215'

    def test_parses_offset(self):
        assert nr._pick_date('2026-12-15T17:30:00+00:00') == '20261215'

    def test_empty_string_returns_empty(self):
        assert nr._pick_date('') == ''

    def test_invalid_returns_empty(self):
        assert nr._pick_date('not-a-date') == ''


# ── build_report ──────────────────────────────────────────────────────────────

class TestBuildReport:
    def _run(self, picks, totals_by_date=None):
        tbd = {'20261215': _totals()} if totals_by_date is None else totals_by_date
        return nr.build_report(picks, tbd)

    def test_model_total_is_sum_of_predicted_scores(self):
        p = _pick(115.0, 108.0)
        report = self._run([p])
        assert report['games'][0]['modelTotal'] == 223.0

    def test_total_edge_model_minus_vegas(self):
        p = _pick(115.0, 108.0)   # model = 223
        report = self._run([p], {'20261215': _totals(ou=220.5)})
        assert report['games'][0]['totalEdge'] == 2.5

    def test_pick_over_when_model_above_vegas(self):
        p = _pick(115.0, 108.0)   # model = 223, vegas = 220.5, edge = +2.5
        report = self._run([p], {'20261215': _totals(ou=220.5)})
        assert report['games'][0]['totalPick'] == 'over'

    def test_pick_under_when_model_below_vegas(self):
        p = _pick(105.0, 108.0)   # model = 213, vegas = 220.5, edge = -7.5
        report = self._run([p], {'20261215': _totals(ou=220.5)})
        assert report['games'][0]['totalPick'] == 'under'

    def test_pick_null_when_edge_below_threshold(self):
        # edge = 0.3, threshold = 0.5
        p = _pick(110.3, 110.0)   # model = 220.3, vegas = 220.0
        report = self._run([p], {'20261215': _totals(ou=220.0)})
        assert report['games'][0]['totalPick'] is None

    def test_pick_null_when_no_vegas_total(self):
        p = _pick(115.0, 108.0)
        report = self._run([p], {})   # no totals at all
        g = report['games'][0]
        assert g['totalPick'] is None
        assert g['vegasTotal'] is None
        assert g['totalEdge'] is None

    def test_result_over_for_completed_game(self):
        p = _pick(115.0, 108.0, home_actual=120, away_actual=110)  # actual=230, vegas=220.5
        report = self._run([p], {'20261215': _totals(ou=220.5)})
        assert report['games'][0]['result'] == 'over'

    def test_result_under_for_completed_game(self):
        p = _pick(115.0, 108.0, home_actual=100, away_actual=105)  # actual=205, vegas=220.5
        report = self._run([p], {'20261215': _totals(ou=220.5)})
        assert report['games'][0]['result'] == 'under'

    def test_result_push_for_exact_match(self):
        p = _pick(110.0, 110.5, home_actual=115, away_actual=105)  # actual=220, vegas=220
        report = self._run([p], {'20261215': _totals(ou=220.0)})
        assert report['games'][0]['result'] == 'push'

    def test_accuracy_none_for_no_completed_games(self):
        p = _pick(115.0, 108.0)   # no actual scores
        report = self._run([p])
        assert report['accuracy'] is None

    def test_accuracy_computed_for_completed_games(self):
        p = _pick(115.0, 108.0, home_actual=120, away_actual=110)
        report = self._run([p], {'20261215': _totals(ou=220.5)})
        acc = report['accuracy']
        assert acc is not None
        assert acc['gamesCompleted'] == 1
        assert acc['mae'] == abs(223.0 - 230.0)

    def test_games_sorted_by_edge_descending(self):
        picks = [
            _pick(110.0, 110.0, home_team='BOS', away_team='NYK'),  # model=220, edge=+1
            _pick(130.0, 110.0, home_team='LAL', away_team='GSW'),  # model=240, edge=+10
            _pick(100.0, 100.0, home_team='MIL', away_team='CHI'),  # model=200, edge=-5
        ]
        totals = {
            '20261215': {
                'BOS|NYK': 219.0,
                'LAL|GSW': 230.0,
                'MIL|CHI': 205.0,
            }
        }
        report = nr.build_report(picks, totals)
        edges = [abs(g['totalEdge']) for g in report['games']]
        assert edges == sorted(edges, reverse=True)

    def test_report_has_required_keys(self):
        report = self._run([])
        assert 'generatedAt' in report
        assert 'games' in report
        assert 'accuracy' in report
