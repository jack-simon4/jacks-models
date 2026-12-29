"""
Tests for the newsletter gate, idempotency guards, and generate_last_updated.py.

Covers:
  - eval_gate: empty when data is clean and picks exist
  - eval_gate: reason added when data-health says degraded
  - eval_gate: reason added when sport-with-games-today has stale entry
  - eval_gate: reason added when picks_count == 0
  - _already_sent: returns True when Firestore doc exists and no FORCE_RESEND
  - _already_sent: returns False when FORCE_RESEND is set
  - _already_sent: returns False when db is None
  - generate_last_updated.build(): includes only OK sports, omits failed ones
  - generate_last_updated.build(): MLB offseason handled (included if OK)
"""

import json
import os
import sys
from datetime import datetime, timezone, timedelta

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))

import send_newsletter
import generate_last_updated


# ── helpers ───────────────────────────────────────────────────────────────────

def _write_health(tmp_path, data: dict) -> str:
    p = os.path.join(str(tmp_path), 'data-health.json')
    with open(p, 'w') as f:
        json.dump(data, f)
    return p


def _ts(hours_ago: float = 0) -> str:
    t = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


# ── eval_gate tests ───────────────────────────────────────────────────────────

class TestEvalGate:
    def _run(self, by_sport, picks_count, health_data, monkeypatch, tmp_path):
        p = _write_health(tmp_path, health_data)
        monkeypatch.setattr(send_newsletter, 'DATA_HEALTH_PATH', p)
        return send_newsletter.eval_gate(by_sport, picks_count)

    def test_empty_reasons_when_all_ok(self, monkeypatch, tmp_path):
        health = {'degraded': False, 'reasons': [], 'entries': {
            'nba_stats': {'status': 'ok', 'stale': False},
        }}
        reasons = self._run({'NBA': []}, picks_count=5, health_data=health,
                            monkeypatch=monkeypatch, tmp_path=tmp_path)
        assert reasons == []

    def test_degraded_flag_adds_reasons(self, monkeypatch, tmp_path):
        health = {'degraded': True, 'reasons': ['nfl_stats: stale'], 'entries': {}}
        reasons = self._run({}, picks_count=3, health_data=health,
                            monkeypatch=monkeypatch, tmp_path=tmp_path)
        assert any('nfl_stats' in r for r in reasons)

    def test_sport_with_stale_data_adds_reason(self, monkeypatch, tmp_path):
        health = {'degraded': False, 'reasons': [], 'entries': {
            'nba_stats': {'status': 'ok', 'stale': True},
        }}
        reasons = self._run({'NBA': []}, picks_count=3, health_data=health,
                            monkeypatch=monkeypatch, tmp_path=tmp_path)
        assert any('NBA' in r for r in reasons)

    def test_sport_not_in_today_does_not_trigger(self, monkeypatch, tmp_path):
        health = {'degraded': False, 'reasons': [], 'entries': {
            'nfl_stats': {'status': 'ok', 'stale': True},
        }}
        # NFL stale but no NFL games today
        reasons = self._run({'NBA': []}, picks_count=3, health_data=health,
                            monkeypatch=monkeypatch, tmp_path=tmp_path)
        assert reasons == []

    def test_zero_picks_adds_reason(self, monkeypatch, tmp_path):
        health = {'degraded': False, 'reasons': [], 'entries': {}}
        reasons = self._run({}, picks_count=0, health_data=health,
                            monkeypatch=monkeypatch, tmp_path=tmp_path)
        assert any('picks_count=0' in r for r in reasons)

    def test_missing_health_file_gives_no_spurious_reasons(self, monkeypatch, tmp_path):
        monkeypatch.setattr(send_newsletter, 'DATA_HEALTH_PATH',
                            os.path.join(str(tmp_path), 'nonexistent.json'))
        reasons = send_newsletter.eval_gate({'NBA': []}, 5)
        assert reasons == []   # graceful empty-dict fallback

    def test_multiple_issues_all_returned(self, monkeypatch, tmp_path):
        health = {
            'degraded': True,
            'reasons': ['nfl_stats: stale'],
            'entries': {'nba_stats': {'stale': True}},
        }
        reasons = self._run({'NBA': [], 'NFL': []}, picks_count=0,
                            health_data=health, monkeypatch=monkeypatch, tmp_path=tmp_path)
        assert len(reasons) >= 3   # nfl_stats degraded + nba stale + picks==0


# ── idempotency tests ─────────────────────────────────────────────────────────

class _FakeDoc:
    def __init__(self, exists: bool, data: dict = None):
        self.exists = exists
        self._data  = data or {}
    def to_dict(self):
        return self._data


class _FakeNewsletterCol:
    def __init__(self, exists: bool):
        self._exists = exists
    def document(self, _):
        return self
    def get(self):
        return _FakeDoc(self._exists, {'postId': 'test123', 'status': 'confirmed'})


class _FakeDB:
    def __init__(self, newsletter_exists: bool):
        self._col = _FakeNewsletterCol(newsletter_exists)
    def collection(self, name):
        return self._col


class TestAlreadySent:
    def test_returns_true_when_doc_exists(self, monkeypatch):
        monkeypatch.setattr(send_newsletter, 'FORCE_RESEND', '')
        db = _FakeDB(newsletter_exists=True)
        assert send_newsletter._already_sent(db, '2026-01-15') is True

    def test_returns_false_when_doc_missing(self, monkeypatch):
        monkeypatch.setattr(send_newsletter, 'FORCE_RESEND', '')
        db = _FakeDB(newsletter_exists=False)
        assert send_newsletter._already_sent(db, '2026-01-15') is False

    def test_returns_false_when_force_resend_set(self, monkeypatch):
        monkeypatch.setattr(send_newsletter, 'FORCE_RESEND', '1')
        db = _FakeDB(newsletter_exists=True)
        assert send_newsletter._already_sent(db, '2026-01-15') is False

    def test_returns_false_when_db_is_none(self, monkeypatch):
        monkeypatch.setattr(send_newsletter, 'FORCE_RESEND', '')
        assert send_newsletter._already_sent(None, '2026-01-15') is False


# ── generate_last_updated tests ───────────────────────────────────────────────

class TestGenerateLastUpdated:
    def _now(self):
        return datetime(2025, 12, 15, 12, 0, 0, tzinfo=timezone.utc)

    def test_includes_ok_sports(self):
        freshness = {
            'nba_stats': {'status': 'ok',  'rows': 30, 'timestamp': _ts(1)},
            'nfl_stats': {'status': 'ok',  'rows': 32, 'timestamp': _ts(2)},
        }
        out = generate_last_updated.build(freshness, self._now())
        assert 'NBA' in out['sports']
        assert 'NFL' in out['sports']

    def test_excludes_failed_sports(self):
        freshness = {
            'nba_stats': {'status': 'stale_kept', 'rows': 30, 'timestamp': _ts(1)},
        }
        out = generate_last_updated.build(freshness, self._now())
        assert 'NBA' not in out['sports']

    def test_uses_first_ok_key(self):
        freshness = {
            'mlb_hitters': {'status': 'stale_kept', 'rows': 10, 'timestamp': _ts(1)},
            'mlb_pitchers': {'status': 'ok',         'rows': 20, 'timestamp': _ts(1)},
        }
        out = generate_last_updated.build(freshness, self._now())
        assert 'MLB' in out['sports']
        assert out['sports']['MLB']['rows'] == 20

    def test_empty_freshness_gives_no_sports(self):
        out = generate_last_updated.build({}, self._now())
        assert out['sports'] == {}

    def test_output_has_required_keys(self):
        out = generate_last_updated.build({}, self._now())
        assert 'date' in out
        assert 'generatedAt' in out
        assert 'sports' in out

    def test_approximated_included(self):
        freshness = {
            'nba_stats': {'status': 'approximated', 'rows': 30, 'timestamp': _ts(1)},
        }
        out = generate_last_updated.build(freshness, self._now())
        assert 'NBA' in out['sports']

    def test_fallback_prior_season_included(self):
        freshness = {
            'ncaaf_stats': {'status': 'fallback_prior_season', 'rows': 50, 'timestamp': _ts(1)},
        }
        out = generate_last_updated.build(freshness, self._now())
        assert 'NCAAF' in out['sports']
