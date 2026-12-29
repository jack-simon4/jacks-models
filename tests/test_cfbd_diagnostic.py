"""
Item 2: CFBD diagnostic + 429-stop tests.

Covers:
  - _log_cfbd_error prints status code, body[:300], and rate-limit headers (never the key)
  - fetch_ncaaf_stats._api: on 429 → _cfbd_paused=True, returns []
  - fetch_ncaaf_stats._api: when already paused → no requests.get call, returns []
  - fetch_ncaaf_stats.build: when _cfbd_paused after fetch → stale_kept, exit 0
  - generate_ncaaf_picks._cfbd_get: on 429 → _cfbd_paused=True, returns (resp, False)
  - generate_ncaaf_picks._cfbd_get: when paused → no requests.get call, returns (None, False)
  - generate_ncaaf_picks.generate_ncaaf_picks: ESPN fallback triggered when _cfbd_paused
  - update_ncaaf_results._cfbd_get: on 429 → _cfbd_paused=True, returns ([], True)
  - update_ncaaf_results._cfbd_get: when paused → no requests.get call, returns ([], True)
  - update_ncaaf_results.update_ncaaf_results: stale_kept freshness when _cfbd_paused
"""

import os
import sys
import unittest.mock as mock

import pytest
import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import fetch_ncaaf_stats as fn
import generate_ncaaf_picks as gp
import update_ncaaf_results as ur


def _resp(status_code, text='error body', rl_headers=None):
    """Minimal mock HTTP response with the attributes the CFBD helpers need."""
    r = mock.Mock()
    r.status_code = status_code
    r.text = text
    r.headers = rl_headers or {}   # plain dict so .items() is iterable
    if status_code >= 400:
        err = requests.exceptions.HTTPError(response=r)
        r.raise_for_status.side_effect = err
    else:
        r.raise_for_status.return_value = None
    r.json.return_value = []
    return r


# ── fetch_ncaaf_stats diagnostics ─────────────────────────────────────────────

class TestFetchNcaafStatsDiagnostic:

    @pytest.fixture(autouse=True)
    def _reset(self, monkeypatch):
        monkeypatch.setattr(fn, '_cfbd_paused', False)
        monkeypatch.setattr(fn, 'API_KEY', 'testkey')

    def test_log_error_prints_status_and_body(self, capsys):
        r = _resp(503, text='service unavailable right here')
        fn._log_cfbd_error(r, '/games')
        out = capsys.readouterr().out
        assert '503' in out
        assert 'service unavailable right here' in out

    def test_log_error_prints_rate_limit_headers(self, capsys):
        rl = {'X-RateLimit-Remaining': '0', 'Retry-After': '60'}
        r = _resp(429, rl_headers=rl)
        fn._log_cfbd_error(r, '/games')
        out = capsys.readouterr().out
        assert 'X-RateLimit-Remaining' in out or 'Retry-After' in out

    def test_log_error_never_prints_api_key(self, capsys, monkeypatch):
        monkeypatch.setattr(fn, 'API_KEY', 'supersecretkey123')
        r = _resp(503, text='some error message')
        fn._log_cfbd_error(r, '/games')
        out = capsys.readouterr().out
        assert 'supersecretkey123' not in out

    def test_api_429_sets_paused_flag(self, monkeypatch):
        monkeypatch.setattr(fn.requests, 'get', mock.Mock(return_value=_resp(429)))
        fn._api('/games')
        assert fn._cfbd_paused is True

    def test_api_429_returns_empty_list(self, monkeypatch):
        monkeypatch.setattr(fn.requests, 'get', mock.Mock(return_value=_resp(429)))
        result = fn._api('/games')
        assert result == []

    def test_api_paused_skips_requests(self, monkeypatch):
        monkeypatch.setattr(fn, '_cfbd_paused', True)
        get_mock = mock.Mock()
        monkeypatch.setattr(fn.requests, 'get', get_mock)
        fn._api('/games')
        get_mock.assert_not_called()

    def test_build_stale_kept_when_paused_after_fetch(self, monkeypatch):
        monkeypatch.setattr(fn, '_validate_key', lambda: True)
        prior_df = mock.MagicMock()
        prior_df.index = ['TeamA', 'TeamB']
        monkeypatch.setattr(fn, 'load_prior', lambda: prior_df)
        monkeypatch.setattr(fn, 'fetch_game_stats', lambda y: {})
        # Pre-set paused so the check inside build() fires
        monkeypatch.setattr(fn, '_cfbd_paused', True)

        calls = []
        monkeypatch.setattr(fn, 'update_freshness',
                            lambda *a, **kw: calls.append((a, kw)))

        with pytest.raises(SystemExit) as exc:
            fn.build()

        assert exc.value.code == 0
        assert any(kw.get('status') == 'stale_kept' for _, kw in calls)


# ── generate_ncaaf_picks diagnostics ──────────────────────────────────────────

class TestGenerateNcaafPicksDiagnostic:

    @pytest.fixture(autouse=True)
    def _reset(self, monkeypatch):
        monkeypatch.setattr(gp, '_cfbd_paused', False)
        monkeypatch.setattr(gp, 'API_KEY', 'testkey')

    def test_cfbd_get_429_sets_paused(self, monkeypatch):
        monkeypatch.setattr(gp.requests, 'get', mock.Mock(return_value=_resp(429)))
        gp._cfbd_get(f'{gp.BASE}/games', {}, 'w1')
        assert gp._cfbd_paused is True

    def test_cfbd_get_429_returns_resp_false(self, monkeypatch):
        r429 = _resp(429)
        monkeypatch.setattr(gp.requests, 'get', mock.Mock(return_value=r429))
        resp, ok = gp._cfbd_get(f'{gp.BASE}/games', {}, 'w1')
        assert ok is False

    def test_cfbd_get_paused_skips_requests(self, monkeypatch):
        monkeypatch.setattr(gp, '_cfbd_paused', True)
        get_mock = mock.Mock()
        monkeypatch.setattr(gp.requests, 'get', get_mock)
        result = gp._cfbd_get(f'{gp.BASE}/games', {}, 'w1')
        get_mock.assert_not_called()
        assert result == (None, False)

    def test_espn_fallback_called_when_paused(self, monkeypatch):
        monkeypatch.setattr(gp, '_cfbd_paused', True)
        monkeypatch.setattr(gp, 'load_stats', lambda: {'TeamA': {'oRating': 1.0}})

        espn_calls = []
        def _fake_espn(weeks):
            espn_calls.append(weeks)
            return []
        monkeypatch.setattr(gp, 'fetch_schedule_espn', _fake_espn)

        gp.generate_ncaaf_picks()
        assert len(espn_calls) == 1


# ── update_ncaaf_results diagnostics ──────────────────────────────────────────

class TestUpdateNcaafResultsDiagnostic:

    @pytest.fixture(autouse=True)
    def _reset(self, monkeypatch):
        monkeypatch.setattr(ur, '_cfbd_paused', False)
        monkeypatch.setattr(ur, 'CFBD_API_KEY', 'testkey')

    def test_cfbd_get_429_sets_paused(self, monkeypatch):
        monkeypatch.setattr(ur.requests, 'get', mock.Mock(return_value=_resp(429)))
        result = ur._cfbd_get('/games', {'year': 2026})
        assert ur._cfbd_paused is True
        assert result == ([], True)

    def test_cfbd_get_paused_returns_empty_true(self, monkeypatch):
        monkeypatch.setattr(ur, '_cfbd_paused', True)
        get_mock = mock.Mock()
        monkeypatch.setattr(ur.requests, 'get', get_mock)
        result = ur._cfbd_get('/games', {'year': 2026})
        get_mock.assert_not_called()
        assert result == ([], True)

    def test_stale_kept_freshness_when_paused(self, monkeypatch):
        monkeypatch.setattr(ur, 'SA_JSON', '{"type":"service_account"}')
        monkeypatch.setattr(ur, '_cfbd_paused', True)
        monkeypatch.setattr(ur, 'fetch_completed_games', lambda: ([], [], False))

        calls = []
        monkeypatch.setattr(ur, 'update_freshness',
                            lambda *a, **kw: calls.append((a, kw)))

        ur.update_ncaaf_results()

        assert any(kw.get('status') == 'stale_kept' for _, kw in calls)
