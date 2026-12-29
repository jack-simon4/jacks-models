"""
Step 11: CFBD API key validation tests.

Covers:
  - _validate_key returns False on HTTP 401
  - _validate_key returns False on HTTP 403
  - _validate_key returns True on HTTP 200
  - _validate_key returns True on network error (non-fatal)
  - build() calls update_freshness('stale_kept') and exits 0 when key is invalid
"""

import os
import sys
import unittest.mock as mock

import pytest
import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import fetch_ncaaf_stats


def _mock_resp(status_code: int, text: str = 'error', rl_headers: dict = None):
    """Build a mock response with the attributes _api/_log_cfbd_error need."""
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


class TestValidateKey:

    @pytest.fixture(autouse=True)
    def _reset_paused(self, monkeypatch):
        """Isolate _cfbd_paused state between tests."""
        monkeypatch.setattr(fetch_ncaaf_stats, '_cfbd_paused', False)

    def test_401_returns_false(self, capsys):
        with mock.patch('fetch_ncaaf_stats.requests.get',
                        return_value=_mock_resp(401)):
            with mock.patch.object(fetch_ncaaf_stats, 'API_KEY', 'bad_key'):
                result = fetch_ncaaf_stats._validate_key()
        assert result is False
        out = capsys.readouterr().out
        assert '::error::' in out
        assert '401' in out

    def test_403_returns_false(self, capsys):
        with mock.patch('fetch_ncaaf_stats.requests.get',
                        return_value=_mock_resp(403)):
            with mock.patch.object(fetch_ncaaf_stats, 'API_KEY', 'bad_key'):
                result = fetch_ncaaf_stats._validate_key()
        assert result is False
        assert '403' in capsys.readouterr().out

    def test_200_returns_true(self):
        with mock.patch('fetch_ncaaf_stats.requests.get',
                        return_value=_mock_resp(200)):
            with mock.patch.object(fetch_ncaaf_stats, 'API_KEY', 'good_key'):
                result = fetch_ncaaf_stats._validate_key()
        assert result is True

    def test_other_status_returns_true(self):
        # e.g., 500 — not an auth failure, let main fetch handle it
        with mock.patch('fetch_ncaaf_stats.requests.get',
                        return_value=_mock_resp(500)):
            with mock.patch.object(fetch_ncaaf_stats, 'API_KEY', 'key'):
                result = fetch_ncaaf_stats._validate_key()
        assert result is True

    def test_network_error_returns_true(self, capsys):
        with mock.patch('fetch_ncaaf_stats.requests.get',
                        side_effect=requests.RequestException('timeout')):
            with mock.patch.object(fetch_ncaaf_stats, 'API_KEY', 'key'):
                with mock.patch('fetch_ncaaf_stats.time.sleep'):
                    result = fetch_ncaaf_stats._validate_key()
        assert result is True
        assert 'non-fatal' in capsys.readouterr().out


class TestBuildKeyGuard:
    """build() should exit cleanly when _validate_key returns False."""

    def test_invalid_key_writes_stale_kept_and_exits_0(self, monkeypatch):
        monkeypatch.setattr(fetch_ncaaf_stats, 'API_KEY', 'bad_key')
        monkeypatch.setattr(fetch_ncaaf_stats, '_validate_key', lambda: False)

        calls = []
        monkeypatch.setattr(fetch_ncaaf_stats, 'update_freshness',
                            lambda *a, **kw: calls.append((a, kw)))

        with pytest.raises(SystemExit) as exc:
            fetch_ncaaf_stats.build()

        assert exc.value.code == 0
        assert any(kw.get('status') == 'stale_kept' for _, kw in calls)
