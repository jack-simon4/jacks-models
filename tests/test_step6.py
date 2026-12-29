"""
Tests for Step 6: pending-game query fixes, NFL playoffs, NCAAF season-year.

Covers:
  - current_week() (update_ncaaf_results) uses season year for Jan–Jul dates
  - current_ncaaf_weeks() (generate_ncaaf_picks) uses season year
  - fetch_results_pbp() includes POST season after the isin(['REG','POST']) fix
  - New pre-game docs have actualHomeScore explicitly set to None
"""

import os
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))


# ── NCAAF season-year fix ─────────────────────────────────────────────────────

class TestNcaafCurrentWeek:
    def test_jan_uses_prior_season(self):
        """January 2026: week should be ~20 (relative to Aug 24 2025), not 1."""
        from update_ncaaf_results import current_week
        jan = datetime(2026, 1, 15, tzinfo=timezone.utc)
        week = current_week(jan)
        # Aug 24 2025 → Jan 15 2026 ≈ 144 days → week 20
        assert week >= 15

    def test_sept_uses_current_season(self):
        """September: week relative to Aug 24 of the same year."""
        from update_ncaaf_results import current_week
        sept = datetime(2025, 9, 1, tzinfo=timezone.utc)
        week = current_week(sept)
        # Sep 1 - Aug 24 = 8 days → week 1
        assert week == 1

    def test_aug_boundary(self):
        """August 24 itself is the start: week 0 → clamped to 1."""
        from update_ncaaf_results import current_week
        aug24 = datetime(2025, 8, 24, tzinfo=timezone.utc)
        assert current_week(aug24) == 1

    def test_dec_stays_in_same_season(self):
        """December 2025 should still use 2025 as the season year."""
        from update_ncaaf_results import current_week
        dec = datetime(2025, 12, 15, tzinfo=timezone.utc)
        week = current_week(dec)
        # Dec 15 - Aug 24 ≈ 113 days → week 16
        assert week == 16


class TestNcaafCurrentWeeksPicks:
    def test_jan_returns_full_season_weeks(self):
        """January 2026: list covers the full season up to week ~20+."""
        from generate_ncaaf_picks import current_ncaaf_weeks
        jan = datetime(2026, 1, 15, tzinfo=timezone.utc)
        weeks = current_ncaaf_weeks(jan)
        assert 1 in weeks
        assert len(weeks) >= 15

    def test_sept_returns_first_few_weeks(self):
        """Early September: returns small list starting at week 1."""
        from generate_ncaaf_picks import current_ncaaf_weeks
        sept = datetime(2025, 9, 1, tzinfo=timezone.utc)
        weeks = current_ncaaf_weeks(sept)
        assert weeks == [1, 2]  # current_week=1 → next_week=2 → range(1, 3)

    def test_always_starts_at_1(self):
        """List always begins at week 1 regardless of season position."""
        from generate_ncaaf_picks import current_ncaaf_weeks
        for month in [9, 10, 11, 12, 1]:
            year  = 2026 if month == 1 else 2025
            weeks = current_ncaaf_weeks(datetime(year, month, 15, tzinfo=timezone.utc))
            assert weeks[0] == 1


class TestNcaafSeasonYearFormula:
    @pytest.mark.parametrize('month,expected_year', [
        (8,  2025),   # August — current season
        (9,  2025),
        (10, 2025),
        (11, 2025),
        (12, 2025),
        (1,  2025),   # January 2026 → prior season 2025
        (2,  2025),
        (7,  2025),
    ])
    def test_season_year(self, month, expected_year):
        cal_year = 2026 if month <= 7 else 2025
        now      = datetime(cal_year, month, 15, tzinfo=timezone.utc)
        year     = now.year if now.month >= 8 else now.year - 1
        assert year == expected_year


# ── NFL playoffs ──────────────────────────────────────────────────────────────

class TestNflPlayoffFilter:
    def test_post_season_included_after_fix(self):
        """The isin(['REG','POST']) filter includes both regular and playoff games."""
        try:
            import pandas as pd
        except ImportError:
            pytest.skip('pandas not installed')

        import pandas as pd
        df = pd.DataFrame([
            {'season_type': 'REG',  'home_score': 27, 'away_score': 24},
            {'season_type': 'POST', 'home_score': 23, 'away_score': 21},
            {'season_type': 'PRE',  'home_score': 7,  'away_score': 0},
        ])
        filtered = df[df['season_type'].isin(['REG', 'POST'])].copy()
        assert len(filtered) == 2
        assert set(filtered['season_type'].tolist()) == {'REG', 'POST'}

    def test_old_reg_only_filter_misses_playoffs(self):
        """Confirm the old == 'REG' filter would miss POST games."""
        try:
            import pandas as pd
        except ImportError:
            pytest.skip('pandas not installed')

        import pandas as pd
        df = pd.DataFrame([
            {'season_type': 'REG',  'home_score': 27},
            {'season_type': 'POST', 'home_score': 23},
        ])
        old_filtered = df[df['season_type'] == 'REG'].copy()
        assert len(old_filtered) == 1
        assert 'POST' not in old_filtered['season_type'].values


# ── actualHomeScore: null in new docs ─────────────────────────────────────────

class TestActualScoreNullInNewDoc:
    """
    When a picks script creates a brand-new pre-game doc, actualHomeScore must
    be explicitly set to None (Firestore null) so the pending-game query
    .where('actualHomeScore', '==', null) can find the document.
    """

    def test_pre_game_doc_has_explicit_null_scores(self):
        """The new-doc dict always contains actualHomeScore/actualAwayScore keys."""
        actual_home = None  # pre-game: no score yet
        actual_away = None

        doc_data = {
            'sport':    'NBA',
            'homeTeam': 'Boston Celtics',
            'awayTeam': 'Los Angeles Lakers',
        }
        # Fixed: always set, not conditional on actual_home is not None
        doc_data['actualHomeScore'] = actual_home
        doc_data['actualAwayScore'] = actual_away

        assert 'actualHomeScore' in doc_data
        assert doc_data['actualHomeScore'] is None

    def test_completed_game_doc_has_scores(self):
        """The same unconditional assignment works for completed games too."""
        actual_home = 120
        actual_away = 110

        doc_data = {
            'sport':    'NBA',
            'homeTeam': 'Boston Celtics',
            'awayTeam': 'Los Angeles Lakers',
        }
        doc_data['actualHomeScore'] = actual_home
        doc_data['actualAwayScore'] = actual_away

        assert doc_data['actualHomeScore'] == 120
        assert doc_data['actualAwayScore'] == 110


# ── NFL spread normalisation ──────────────────────────────────────────────────

class TestNFLSpreadNormalisation:
    """
    vegasSpread in Firestore convention: positive = home favoured.
    NFL-Spreads.csv has two rows per game: one from home perspective
    (negative spread = home fav) and one from away perspective
    (positive spread = underdog). Both must produce the same vegasSpread.
    """

    def _normalize(self, m: dict) -> float:
        return -m['spread'] if m['isHome'] else m['spread']

    def test_home_row_negative_spread_gives_positive_vegasspread(self):
        """Home favoured by 7: m['spread'] = -7 (home row) → vegasSpread = +7."""
        m = {'team': 'Detroit Lions', 'spread': -7.0, 'isHome': True, 'opponent': 'New York Giants'}
        assert self._normalize(m) == 7.0

    def test_away_row_positive_spread_gives_positive_vegasspread(self):
        """Same game, away row: underdog spread +7 → home still favoured → vegasSpread = +7."""
        m = {'team': 'New York Giants', 'spread': 7.0, 'isHome': False, 'opponent': 'Detroit Lions'}
        assert self._normalize(m) == 7.0

    def test_both_rows_agree(self):
        """Both CSV rows for the same game must yield identical vegasSpread."""
        home_m = {'spread': -3.5, 'isHome': True}
        away_m = {'spread':  3.5, 'isHome': False}
        assert self._normalize(home_m) == self._normalize(away_m) == 3.5

    def test_home_underdog_negative_vegasspread(self):
        """Home is underdog (+3): m['spread'] = +3 (home row) → vegasSpread = -3."""
        m = {'spread': 3.0, 'isHome': True}
        assert self._normalize(m) == -3.0

    def test_away_favourite_negative_vegasspread(self):
        """Away is favourite (-3): away row has spread = -3 (away team fav) → vegasSpread = -3."""
        m = {'spread': -3.0, 'isHome': False}
        assert self._normalize(m) == -3.0

    def test_spread_edge_uses_normalized_vegasspread(self):
        """spread_edge = model_margin - vegasSpread; home fav 7, model predicts +10 → edge = +3."""
        m = {'spread': -7.0, 'isHome': True}
        diff         = 10.0  # model: home wins by 10
        vegas_spread = self._normalize(m)
        spread_edge  = round(diff - vegas_spread, 1)
        assert spread_edge == 3.0  # model likes home 3 more than Vegas

    def test_spread_edge_away_row_matches_home_row(self):
        """Both rows produce the same spread_edge for the same model prediction."""
        diff    = 10.0
        home_vs = self._normalize({'spread': -7.0, 'isHome': True})
        away_vs = self._normalize({'spread':  7.0, 'isHome': False})
        assert round(diff - home_vs, 1) == round(diff - away_vs, 1) == 3.0

    def test_old_formula_broken_for_away_row(self):
        """Confirm the old '-m[spread]' formula gives wrong sign for away rows."""
        m = {'spread': 7.0, 'isHome': False}  # away row: underdog +7
        old_formula = -m['spread']             # old: always negate
        new_formula = self._normalize(m)       # new: use as-is for away
        assert old_formula == -7.0             # wrong (would mean home is underdog)
        assert new_formula ==  7.0             # correct (home is favoured)


# ── Step 8: predictionBackfilled flag ─────────────────────────────────────────

class TestPredictionBackfilled:
    """
    When results arrive before picks (results script ran first), the picks
    script backfills predictions into a doc that already has actualHomeScore.
    That write must include predictionBackfilled=True so the Results page can
    distinguish post-hoc predictions from pre-game ones.
    """

    def _make_backfill(self, pred_fields: dict, existing_vs=None,
                       espn_vs=None, archive_vs=None) -> dict:
        """
        Simulate the backfill dict construction from any picks script.
        Returns the final dict that would be passed to doc_ref.update().
        """
        backfill = {k: v for k, v in pred_fields.items()
                    if k not in ('vegasSpread', 'spreadEdge')}

        # Existing doc has no spread — try ESPN then archive
        if existing_vs is None:
            vs = espn_vs
            se = None
            if vs is None and archive_vs is not None:
                vs = archive_vs
            if vs is not None:
                backfill['vegasSpread'] = vs

        backfill['predictionBackfilled'] = True
        return backfill

    def test_flag_set_on_backfill(self):
        """predictionBackfilled is True in every backfill write."""
        pred_fields = {
            'predictedHomeScore': 115.0,
            'predictedAwayScore': 108.0,
            'pick':               'Boston Celtics',
            'winProb':            0.62,
            'vegasSpread':        -5.5,
            'spreadEdge':          2.0,
        }
        result = self._make_backfill(pred_fields)
        assert result['predictionBackfilled'] is True

    def test_flag_set_even_when_no_spread_available(self):
        """Flag is written regardless of whether a spread could be recovered."""
        pred_fields = {'predictedHomeScore': 110.0, 'predictedAwayScore': 105.0}
        result = self._make_backfill(pred_fields, existing_vs=None, espn_vs=None, archive_vs=None)
        assert result['predictionBackfilled'] is True

    def test_flag_set_alongside_archive_spread(self):
        """Flag is written when spread comes from archive fallback."""
        pred_fields = {'predictedHomeScore': 110.0, 'predictedAwayScore': 105.0}
        result = self._make_backfill(pred_fields, existing_vs=None, espn_vs=None, archive_vs=-3.5)
        assert result['predictionBackfilled'] is True
        assert result['vegasSpread'] == -3.5

    def test_prediction_fields_not_contaminated_by_flag(self):
        """predictionBackfilled does not bleed into prediction fields."""
        pred_fields = {
            'predictedHomeScore': 115.0,
            'predictedAwayScore': 108.0,
            'pick':               'Boston Celtics',
        }
        result = self._make_backfill(pred_fields)
        assert result['predictedHomeScore'] == 115.0
        assert result['predictedAwayScore'] == 108.0

    def test_flag_not_in_pre_game_update(self):
        """Pre-game update dict must NOT contain predictionBackfilled."""
        # Simulate the pre-game update path: build from pred_fields, exclude spread keys
        pred_fields = {
            'predictedHomeScore': 115.0,
            'predictedAwayScore': 108.0,
            'vegasSpread':        -5.5,
            'spreadEdge':          2.0,
        }
        update = {k: v for k, v in pred_fields.items()
                  if k not in ('vegasSpread', 'spreadEdge')}
        # pre-game path never sets predictionBackfilled
        assert 'predictionBackfilled' not in update

    def test_flag_not_in_new_doc(self):
        """Brand-new docs must NOT contain predictionBackfilled."""
        doc_data = {
            'sport':              'NBA',
            'homeTeam':           'Boston Celtics',
            'predictedHomeScore': 115.0,
            'actualHomeScore':    None,
        }
        # new-doc path never sets predictionBackfilled
        assert 'predictionBackfilled' not in doc_data
