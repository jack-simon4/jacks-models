"""
Tests for scripts/repair_games.py

Covers:
  - fix_spread: patches null vegasSpread from archive, skips docs with spread,
    skips docs not in archive
  - fix_backfilled: flags completed docs missing the flag, skips pre-game docs,
    skips docs already flagged, skips docs without a prediction
  - _flush_batch: dry-run prints but doesn't call commit, live calls commit once
  - main() argument validation: exits on no mode flag
"""

import sys
import os
import types
import argparse

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))


# ── minimal stubs ─────────────────────────────────────────────────────────────

class _Ref:
    def __init__(self, doc_id: str):
        self.id = doc_id
        self.updates: list[dict] = []

    def update(self, patch: dict):
        self.updates.append(patch)


class _Snap:
    def __init__(self, doc_id: str, data: dict):
        self.id        = doc_id
        self.reference = _Ref(doc_id)
        self._data     = data

    def to_dict(self):
        return dict(self._data)


class _FakeDB:
    def __init__(self, docs: list[_Snap]):
        self._docs = docs
        self.batches: list['_FakeBatch'] = []

    def collection(self, _):
        return self

    def where(self, field, op, value):
        return _FilteredStream(self._docs, field, op, value)

    def stream(self):
        return iter(self._docs)

    def batch(self):
        b = _FakeBatch()
        self.batches.append(b)
        return b


class _FilteredStream:
    def __init__(self, docs, field, op, value):
        self._docs  = docs
        self._field = field
        self._value = value

    def stream(self):
        for d in self._docs:
            if d.to_dict().get(self._field) == self._value:
                yield d


class _FakeBatch:
    def __init__(self):
        self.ops: list[tuple] = []
        self.committed = False

    def update(self, ref, patch):
        self.ops.append((ref, patch))

    def commit(self):
        self.committed = True


# patch commit_with_retry to just call batch.commit()
import repair_games
repair_games.commit_with_retry = lambda batch, label='': batch.commit()


# ── fix_spread tests ──────────────────────────────────────────────────────────

class TestFixSpread:
    def _run(self, docs, archive, dry_run=True, sport=None, limit=None):
        db = _FakeDB(docs)
        original = repair_games.spread_archive.load
        repair_games.spread_archive.load = lambda: archive
        try:
            patched = repair_games.fix_spread(db, sport, dry_run, limit)
        finally:
            repair_games.spread_archive.load = original
        return patched, db

    def test_patches_null_vegasspread_from_archive(self):
        docs = [_Snap('nba_BOS_LAL_2026-01-01', {'sport': 'NBA', 'vegasSpread': None})]
        archive = {'nba_BOS_LAL_2026-01-01': {'vegasSpread': -5.5, 'spreadEdge': 2.0}}
        patched, db = self._run(docs, archive, dry_run=False)
        assert patched == 1
        # live path writes through WriteBatch, not ref.update() directly
        ops = db.batches[0].ops
        assert len(ops) == 1
        assert ops[0][1]['vegasSpread'] == -5.5
        assert ops[0][1]['spreadEdge'] == 2.0

    def test_skips_doc_already_has_spread(self):
        docs = [_Snap('nba_BOS_LAL_2026-01-01', {'sport': 'NBA', 'vegasSpread': -5.5})]
        archive = {'nba_BOS_LAL_2026-01-01': {'vegasSpread': -5.5}}
        patched, db = self._run(docs, archive, dry_run=False)
        assert patched == 0
        assert db.batches == []

    def test_skips_doc_not_in_archive(self):
        docs = [_Snap('nba_BOS_LAL_2026-01-01', {'sport': 'NBA', 'vegasSpread': None})]
        patched, db = self._run(docs, {}, dry_run=False)
        assert patched == 0

    def test_empty_archive_returns_zero(self):
        docs = [_Snap('nba_BOS_LAL_2026-01-01', {'sport': 'NBA', 'vegasSpread': None})]
        patched, db = self._run(docs, {}, dry_run=False)
        assert patched == 0

    def test_patch_without_spreadedge_when_missing_from_archive(self):
        docs = [_Snap('nba_BOS_LAL_2026-01-01', {'vegasSpread': None})]
        archive = {'nba_BOS_LAL_2026-01-01': {'vegasSpread': 3.0}}  # no spreadEdge key
        _, db = self._run(docs, archive, dry_run=False)
        patch = db.batches[0].ops[0][1]
        assert 'vegasSpread' in patch
        assert 'spreadEdge' not in patch

    def test_dry_run_does_not_create_batch(self):
        docs = [_Snap('nba_BOS_LAL_2026-01-01', {'vegasSpread': None})]
        archive = {'nba_BOS_LAL_2026-01-01': {'vegasSpread': -5.5}}
        patched, db = self._run(docs, archive, dry_run=True)
        assert patched == 1
        assert db.batches == []   # dry-run never calls db.batch()

    def test_limit_caps_patches(self):
        docs = [
            _Snap('nba_A_2026-01-01', {'vegasSpread': None}),
            _Snap('nba_B_2026-01-02', {'vegasSpread': None}),
            _Snap('nba_C_2026-01-03', {'vegasSpread': None}),
        ]
        archive = {d.id: {'vegasSpread': -4.0} for d in docs}
        patched, _ = self._run(docs, archive, dry_run=True, limit=2)
        assert patched <= 2


# ── fix_backfilled tests ──────────────────────────────────────────────────────

class TestFixBackfilled:
    def _run(self, docs, dry_run=True, sport=None, limit=None):
        db = _FakeDB(docs)
        patched = repair_games.fix_backfilled(db, sport, dry_run, limit)
        return patched, db

    def _patched_ops(self, db) -> list[dict]:
        """Return all patch dicts from every WriteBatch that was committed."""
        return [patch for batch in db.batches for _, patch in batch.ops]

    def test_flags_completed_doc_without_flag(self):
        docs = [_Snap('nba_BOS_LAL_2026-01-01', {
            'sport': 'NBA', 'actualHomeScore': 115, 'predictedHomeScore': 112.0,
        })]
        patched, db = self._run(docs, dry_run=False)
        assert patched == 1
        ops = self._patched_ops(db)
        assert ops == [{'predictionBackfilled': True}]

    def test_skips_pre_game_doc(self):
        docs = [_Snap('nba_BOS_LAL_2026-01-01', {
            'actualHomeScore': None, 'predictedHomeScore': 112.0,
        })]
        patched, db = self._run(docs, dry_run=False)
        assert patched == 0
        assert db.batches == []

    def test_skips_already_flagged(self):
        docs = [_Snap('nba_BOS_LAL_2026-01-01', {
            'actualHomeScore': 115, 'predictedHomeScore': 112.0,
            'predictionBackfilled': True,
        })]
        patched, db = self._run(docs, dry_run=False)
        assert patched == 0

    def test_skips_no_prediction(self):
        docs = [_Snap('nba_BOS_LAL_2026-01-01', {
            'actualHomeScore': 115, 'predictedHomeScore': None,
        })]
        patched, db = self._run(docs, dry_run=False)
        assert patched == 0

    def test_dry_run_does_not_create_batch(self):
        docs = [_Snap('nba_BOS_LAL_2026-01-01', {
            'actualHomeScore': 115, 'predictedHomeScore': 112.0,
        })]
        patched, db = self._run(docs, dry_run=True)
        assert patched == 1
        assert db.batches == []

    def test_mixed_docs_only_patches_eligible(self):
        docs = [
            _Snap('nba_A', {'actualHomeScore': 110, 'predictedHomeScore': 108.0}),
            _Snap('nba_B', {'actualHomeScore': None, 'predictedHomeScore': 105.0}),
            _Snap('nba_C', {'actualHomeScore': 95,  'predictedHomeScore': 92.0,
                            'predictionBackfilled': True}),
            _Snap('nba_D', {'actualHomeScore': 80,  'predictedHomeScore': None}),
        ]
        patched, db = self._run(docs, dry_run=False)
        assert patched == 1
        ops = self._patched_ops(db)
        assert ops == [{'predictionBackfilled': True}]

    def test_sport_filter_applied(self):
        docs = [
            _Snap('nba_A', {'sport': 'NBA', 'actualHomeScore': 110, 'predictedHomeScore': 108.0}),
            _Snap('nfl_B', {'sport': 'NFL', 'actualHomeScore': 24,  'predictedHomeScore': 21.0}),
        ]
        patched, db = self._run(docs, dry_run=False, sport='NBA')
        assert patched == 1
        ops = self._patched_ops(db)
        assert len(ops) == 1
        assert ops[0] == {'predictionBackfilled': True}


# ── _flush_batch tests ────────────────────────────────────────────────────────

class TestFlushBatch:
    def test_live_calls_commit(self):
        db = _FakeDB([])
        ref1 = _Ref('doc_1')
        ref2 = _Ref('doc_2')
        writes = [(ref1, {'vegasSpread': -3.5}), (ref2, {'vegasSpread': 4.0})]
        n = repair_games._flush_batch(db, writes, 'test', dry_run=False)
        assert n == 2
        assert len(db.batches) == 1
        assert db.batches[0].committed

    def test_dry_run_does_not_create_batch(self):
        db = _FakeDB([])
        ref1 = _Ref('doc_1')
        n = repair_games._flush_batch(db, [(ref1, {'vegasSpread': -3.5})], 'test', dry_run=True)
        assert n == 1
        assert len(db.batches) == 0   # no batch created

    def test_empty_writes_returns_zero(self):
        db = _FakeDB([])
        n = repair_games._flush_batch(db, [], 'test', dry_run=False)
        assert n == 0
        assert len(db.batches) == 0


# ── main() argument validation ────────────────────────────────────────────────

class TestMainArgValidation:
    def test_exits_when_no_mode_flag(self, monkeypatch, capsys):
        monkeypatch.setattr(sys, 'argv', ['repair_games.py'])
        with pytest.raises(SystemExit) as exc_info:
            repair_games.main()
        assert exc_info.value.code != 0
