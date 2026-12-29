"""
Step 13 / Item 3: MLB results quota-protection tests.

Covers:
  - Completed game is staged via batch.update (not doc.reference.update)
  - Docs without gamePk are skipped
  - Docs that are still pending (non-Final status) are skipped
  - Docs with missing scores are skipped
  - Batch is flushed when it reaches the limit
  - commit_with_retry is called for every non-empty batch
  - Query uses actualHomeScore==None field (not sport==MLB) — item 3
  - Non-MLB docs with actualHomeScore==None are skipped in Python — item 3
"""

import os
import sys
import unittest.mock as mock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import update_results


# ── stubs ─────────────────────────────────────────────────────────────────────

class _FakeRef:
    def __init__(self, doc_id: str):
        self.id = doc_id
        self.updates = {}

    def update(self, data):
        self.updates.update(data)


class _FakeDoc:
    def __init__(self, data: dict):
        self._data = data
        self.reference = _FakeRef(data.get('gamePk', 'unknown'))

    def to_dict(self):
        return self._data


class _FakeBatch:
    def __init__(self):
        self.ops: list[tuple] = []   # (ref_id, payload)

    def update(self, ref, data):
        self.ops.append((ref.id, data))


class _FakeDB:
    def __init__(self, docs):
        self._docs = docs
        self.batches: list[_FakeBatch] = []
        self.where_calls: list[tuple] = []   # records positional args of each .where() call

    def batch(self):
        b = _FakeBatch()
        self.batches.append(b)
        return b

    def collection(self, name):
        return self

    def where(self, *args, **kwargs):
        self.where_calls.append(args)
        return self

    def stream(self):
        return iter(self._docs)


def _statsapi_result(status='Final', home=5, away=3):
    return [{'status': status, 'home_score': home, 'away_score': away}]


# ── helpers ───────────────────────────────────────────────────────────────────

def _run(docs, monkeypatch, sa_json='{"type":"service_account"}',
         statsapi_schedule=None, commit_calls=None):
    """
    Patch firebase/statsapi and run update_results().
    Returns the fake db so tests can inspect batch ops.
    """
    db = _FakeDB([d for d in docs if d.to_dict().get('actualHomeScore') is None])

    if statsapi_schedule is None:
        statsapi_schedule = lambda game_id: _statsapi_result()

    captured_commits = commit_calls if commit_calls is not None else []

    def _fake_commit(batch, label):
        captured_commits.append(list(batch.ops))

    monkeypatch.setenv('FIREBASE_SERVICE_ACCOUNT', sa_json)
    monkeypatch.setattr(update_results, 'commit_with_retry', _fake_commit)
    monkeypatch.setattr(update_results.statsapi, 'schedule', statsapi_schedule)
    monkeypatch.setattr(update_results.time, 'sleep', lambda s: None)

    _fake_app = mock.MagicMock()
    _fake_cred = mock.MagicMock()
    with mock.patch('firebase_admin.initialize_app', return_value=_fake_app), \
         mock.patch('firebase_admin.credentials.Certificate', return_value=_fake_cred), \
         mock.patch('firebase_admin.firestore.client', return_value=db), \
         mock.patch('firebase_admin.delete_app'):
        update_results.update_results()

    return db, captured_commits


# ── tests ─────────────────────────────────────────────────────────────────────

class TestBatchWrites:
    def test_completed_game_staged_in_batch(self, monkeypatch):
        docs = [_FakeDoc({'gamePk': 'pk1', 'homeTeam': 'BOS', 'awayTeam': 'NYK',
                          'actualHomeScore': None, 'sport': 'MLB'})]
        db, commits = _run(docs, monkeypatch)
        all_ops = [op for batch in commits for op in batch]
        assert any(payload.get('actualHomeScore') == 5 for _, payload in all_ops)

    def test_doc_without_gamepk_skipped(self, monkeypatch):
        docs = [_FakeDoc({'homeTeam': 'BOS', 'awayTeam': 'NYK',
                          'actualHomeScore': None, 'sport': 'MLB'})]
        db, commits = _run(docs, monkeypatch)
        all_ops = [op for batch in commits for op in batch]
        assert all_ops == []   # nothing staged

    def test_pending_game_not_staged(self, monkeypatch):
        docs = [_FakeDoc({'gamePk': 'pk2', 'homeTeam': 'BOS', 'awayTeam': 'NYK',
                          'actualHomeScore': None, 'sport': 'MLB'})]
        db, commits = _run(
            docs, monkeypatch,
            statsapi_schedule=lambda gid: [{'status': 'In Progress',
                                             'home_score': None, 'away_score': None}]
        )
        all_ops = [op for batch in commits for op in batch]
        assert all_ops == []

    def test_missing_scores_not_staged(self, monkeypatch):
        docs = [_FakeDoc({'gamePk': 'pk3', 'homeTeam': 'BOS', 'awayTeam': 'NYK',
                          'actualHomeScore': None, 'sport': 'MLB'})]
        db, commits = _run(
            docs, monkeypatch,
            statsapi_schedule=lambda gid: [{'status': 'Final',
                                             'home_score': None, 'away_score': None}]
        )
        all_ops = [op for batch in commits for op in batch]
        assert all_ops == []

    def test_batch_flushed_at_limit(self, monkeypatch):
        limit = update_results._BATCH_LIMIT
        docs = [_FakeDoc({'gamePk': f'pk{i}', 'homeTeam': f'H{i}', 'awayTeam': f'A{i}',
                          'actualHomeScore': None, 'sport': 'MLB'})
                for i in range(limit + 1)]

        db, commits = _run(docs, monkeypatch)
        # First flush happens when batch_size hits limit; remainder flushed at end
        assert len(commits) == 2
        total_ops = sum(len(b) for b in commits)
        assert total_ops == limit + 1

    def test_commit_with_retry_called_once_for_small_batch(self, monkeypatch):
        docs = [_FakeDoc({'gamePk': f'pk{i}', 'homeTeam': f'H{i}', 'awayTeam': f'A{i}',
                          'actualHomeScore': None, 'sport': 'MLB'})
                for i in range(3)]
        db, commits = _run(docs, monkeypatch)
        assert len(commits) == 1   # exactly one commit for < limit games
        assert len(commits[0]) == 3


class TestQueryByNullScore:
    def test_query_uses_actual_score_field_not_sport(self, monkeypatch):
        docs = [_FakeDoc({'gamePk': 'pk1', 'homeTeam': 'BOS', 'awayTeam': 'NYK',
                          'actualHomeScore': None, 'sport': 'MLB'})]
        db, _ = _run(docs, monkeypatch)
        # First .where() call must filter on actualHomeScore, not sport
        assert db.where_calls, 'expected at least one .where() call'
        first_field = db.where_calls[0][0]
        assert first_field == 'actualHomeScore', (
            f'expected query on actualHomeScore, got {first_field!r}')

    def test_non_mlb_docs_with_null_score_are_skipped(self, monkeypatch):
        # Firestore returns all null-score docs; Python should skip non-MLB ones
        docs = [
            _FakeDoc({'gamePk': 'pk1', 'homeTeam': 'T1', 'awayTeam': 'T2',
                      'actualHomeScore': None, 'sport': 'NBA'}),   # not MLB
            _FakeDoc({'gamePk': 'pk2', 'homeTeam': 'BOS', 'awayTeam': 'NYK',
                      'actualHomeScore': None, 'sport': 'MLB'}),   # MLB ✓
        ]
        db, commits = _run(docs, monkeypatch)
        all_ops = [op for batch in commits for op in batch]
        # Only the MLB doc should be staged
        assert len(all_ops) == 1
        assert all_ops[0][0] == 'pk2'
