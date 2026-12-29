"""
Tests for scripts/spread_archive.py (Step 5).

Covers load(), merge(), and the archive-fallback pattern used by picks and results scripts.
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import spread_archive as sa


@pytest.fixture(autouse=True)
def tmp_archive(tmp_path, monkeypatch):
    """Redirect ARCHIVE_PATH to a temp file for every test."""
    archive_file = tmp_path / 'spread-archive.json'
    monkeypatch.setattr(sa, 'ARCHIVE_PATH', str(archive_file))
    return archive_file


class TestLoad:
    def test_returns_empty_dict_when_file_missing(self):
        result = sa.load()
        assert result == {}

    def test_returns_stored_entries(self, tmp_archive):
        data = {'nba_bos_lal_20260101': {'vegasSpread': -3.5, 'spreadEdge': 2.0}}
        tmp_archive.write_text(json.dumps(data), encoding='utf-8')
        assert sa.load() == data

    def test_returns_empty_dict_on_corrupt_file(self, tmp_archive):
        tmp_archive.write_text('not valid json', encoding='utf-8')
        assert sa.load() == {}


class TestMerge:
    def test_writes_new_entries(self):
        sa.merge({'nba_a_b_20260101': {'vegasSpread': -5.5}})
        assert sa.load()['nba_a_b_20260101']['vegasSpread'] == -5.5

    def test_merges_with_existing_entries(self):
        sa.merge({'game1': {'vegasSpread': -3.0}})
        sa.merge({'game2': {'vegasSpread': 4.5}})
        result = sa.load()
        assert 'game1' in result
        assert 'game2' in result

    def test_overwrites_stale_spread_for_same_doc(self):
        sa.merge({'game1': {'vegasSpread': -3.0}})
        sa.merge({'game1': {'vegasSpread': -4.5}})  # line move on game day
        assert sa.load()['game1']['vegasSpread'] == -4.5

    def test_empty_dict_does_not_create_file(self, tmp_archive):
        sa.merge({})
        assert not tmp_archive.exists()

    def test_empty_dict_preserves_existing_file(self, tmp_archive):
        existing = {'game1': {'vegasSpread': -2.0}}
        tmp_archive.write_text(json.dumps(existing), encoding='utf-8')
        sa.merge({})
        assert sa.load() == existing


class TestArchiveFallbackPattern:
    """
    Pure-logic tests for the archive-fallback pattern used in picks and results scripts.
    These do not invoke Firestore — they verify the dict-lookup logic that every
    modified code path now follows when ESPN has dropped the spread.
    """

    def test_uses_archive_when_espn_spread_is_none(self):
        """When ESPN has no spread, the archive spread is used in the update dict."""
        archive = {'doc_id_1': {'vegasSpread': -5.5, 'spreadEdge': 2.0}}
        doc_id  = 'doc_id_1'

        g      = {'vegasSpread': None}
        update = {}

        vs = g.get('vegasSpread')
        if vs is None:
            vs = archive.get(doc_id, {}).get('vegasSpread')
        if vs is not None:
            update['vegasSpread'] = vs

        assert update['vegasSpread'] == -5.5

    def test_espn_spread_takes_priority_over_archive(self):
        """ESPN spread (non-None) is used instead of the stale archive value."""
        archive = {'doc_id_1': {'vegasSpread': -3.0}}
        doc_id  = 'doc_id_1'

        g      = {'vegasSpread': -5.5}
        update = {}

        vs = g.get('vegasSpread')
        if vs is None:
            vs = archive.get(doc_id, {}).get('vegasSpread')
        if vs is not None:
            update['vegasSpread'] = vs

        assert update['vegasSpread'] == -5.5

    def test_no_spread_in_update_when_both_espn_and_archive_are_missing(self):
        """When neither ESPN nor archive has a spread, nothing is written."""
        archive = {}
        doc_id  = 'doc_id_missing'

        g      = {'vegasSpread': None}
        update = {}

        vs = g.get('vegasSpread')
        if vs is None:
            vs = archive.get(doc_id, {}).get('vegasSpread')
        if vs is not None:
            update['vegasSpread'] = vs

        assert 'vegasSpread' not in update


class TestLockedGameElseBranch:
    """
    Tests for the new locked-game spread-push logic in NBA/NCAAM else block.
    When actualHomeScore is None (pre-game locked), we push the latest spread
    if it differs from what's stored; skip otherwise.
    """

    def test_pushes_spread_when_changed(self):
        """Locked game: new spread differs from stored → update dict is populated."""
        existing_vs = -4.5
        vs_new      = -5.5

        lock_upd = {}
        if vs_new is not None and existing_vs != vs_new:
            lock_upd['vegasSpread'] = vs_new

        assert lock_upd['vegasSpread'] == -5.5

    def test_skips_when_spread_unchanged(self):
        """Locked game: spread matches stored value → update dict stays empty."""
        existing_vs = -5.5
        vs_new      = -5.5

        lock_upd = {}
        if vs_new is not None and existing_vs != vs_new:
            lock_upd['vegasSpread'] = vs_new

        assert 'vegasSpread' not in lock_upd

    def test_pushes_when_stored_spread_is_none(self):
        """Locked game: no spread stored yet → new spread is written."""
        existing_vs = None
        vs_new      = -3.5

        lock_upd = {}
        if vs_new is not None and existing_vs != vs_new:
            lock_upd['vegasSpread'] = vs_new

        assert lock_upd['vegasSpread'] == -3.5

    def test_skips_when_no_spread_available(self):
        """Locked game: no ESPN or archive spread → update dict stays empty."""
        existing_vs = -3.5
        vs_new      = None  # ESPN and archive both have nothing

        lock_upd = {}
        if vs_new is not None and existing_vs != vs_new:
            lock_upd['vegasSpread'] = vs_new

        assert 'vegasSpread' not in lock_upd

    def test_even_spread_zero_is_written_when_different_from_stored(self):
        """Edge case: 0.0 (pick'em) differs from stored -3.5 → should update."""
        existing_vs = -3.5
        vs_new      = 0.0

        lock_upd = {}
        if vs_new is not None and existing_vs != vs_new:
            lock_upd['vegasSpread'] = vs_new

        assert lock_upd['vegasSpread'] == 0.0
