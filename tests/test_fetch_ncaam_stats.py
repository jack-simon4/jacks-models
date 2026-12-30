"""
Tests for scripts/fetch_ncaam_stats.py — Step 8: diagnostic logging on bad response.

Covers:
  - _extract_title: found, missing, case-insensitive
  - _log_bad_response: status, content-type, title, body snippet, server/cf-ray/location
  - fetch_csv: 3 attempts max, Referer in headers, stale_kept on failure
  - fetch_csv: success path returns rows
"""

import io
import os
import sys
import types
import unittest.mock as mock
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import fetch_ncaam_stats


# ── _extract_title ─────────────────────────────────────────────────────────────

class TestExtractTitle:
    def test_finds_title(self):
        assert fetch_ncaam_stats._extract_title('<html><title>Cloudflare</title></html>') == 'Cloudflare'

    def test_case_insensitive(self):
        assert fetch_ncaam_stats._extract_title('<TITLE>Block Page</TITLE>') == 'Block Page'

    def test_returns_empty_when_no_title(self):
        assert fetch_ncaam_stats._extract_title('<html>no title here</html>') == ''

    def test_strips_whitespace(self):
        assert fetch_ncaam_stats._extract_title('<title>  spaces  </title>') == 'spaces'

    def test_multiline_title(self):
        assert fetch_ncaam_stats._extract_title('<title>\n  Attention\n</title>') == 'Attention'


# ── _log_bad_response ──────────────────────────────────────────────────────────

def _mock_response(status=403, body=b'<html><title>Blocked</title></html>',
                   headers=None):
    r = mock.MagicMock()
    r.status_code = status
    r.content     = body
    r.headers     = {
        'content-type': 'text/html; charset=utf-8',
        'server':       'cloudflare',
        'cf-ray':       'abc123',
        'location':     '',
        **(headers or {}),
    }
    return r


class TestLogBadResponse:
    def test_logs_status_code(self, capsys):
        r = _mock_response(status=403)
        fetch_ncaam_stats._log_bad_response(r, 'https://example.com', 1)
        out = capsys.readouterr().out
        assert '403' in out

    def test_logs_content_type(self, capsys):
        r = _mock_response()
        fetch_ncaam_stats._log_bad_response(r, 'https://example.com', 1)
        out = capsys.readouterr().out
        assert 'text/html' in out

    def test_logs_title(self, capsys):
        r = _mock_response(body=b'<html><title>Just a moment</title></html>')
        fetch_ncaam_stats._log_bad_response(r, 'https://example.com', 1)
        out = capsys.readouterr().out
        assert 'Just a moment' in out

    def test_logs_server_and_cf_ray(self, capsys):
        r = _mock_response(headers={'server': 'cloudflare', 'cf-ray': 'xyz789'})
        fetch_ncaam_stats._log_bad_response(r, 'https://example.com', 1)
        out = capsys.readouterr().out
        assert 'cloudflare' in out
        assert 'xyz789' in out

    def test_logs_body_snippet_max_300_chars(self, capsys):
        long_body = ('x' * 500).encode()
        r = _mock_response(body=long_body)
        fetch_ncaam_stats._log_bad_response(r, 'https://example.com', 1)
        out = capsys.readouterr().out
        # The snippet in the output must not exceed 300 chars of body content
        # (the full output line will be longer due to the prefix)
        assert 'x' * 300 in out
        assert 'x' * 301 not in out

    def test_logs_location_header(self, capsys):
        r = _mock_response(headers={'location': 'https://redirect.example.com/'})
        fetch_ncaam_stats._log_bad_response(r, 'https://example.com', 1)
        out = capsys.readouterr().out
        assert 'redirect.example.com' in out


# ── fetch_csv ─────────────────────────────────────────────────────────────────

_CSV_BODY = b'rank,team,conf,record,adjoe,adjde,adjt\n1,Duke,ACC,15-2,120.0,90.0,70.0\n'


class TestFetchCsv:
    def test_referer_in_headers(self):
        assert 'Referer' in fetch_ncaam_stats.HEADERS
        assert 'barttorvik.com' in fetch_ncaam_stats.HEADERS['Referer']

    def test_success_returns_rows(self, monkeypatch):
        resp = _mock_response(status=200, body=_CSV_BODY)
        monkeypatch.setattr('requests.get', mock.Mock(return_value=resp))
        rows = fetch_ncaam_stats.fetch_csv(2027)
        assert len(rows) == 1
        assert rows[0]['team'] == 'Duke'

    def test_max_three_attempts_on_bad_response(self, monkeypatch):
        """Non-CSV 200 response exhausts all 3 attempts, no more."""
        resp = _mock_response(status=200, body=b'<html>block</html>')
        get_mock = mock.Mock(return_value=resp)
        monkeypatch.setattr('requests.get', get_mock)
        monkeypatch.setattr(fetch_ncaam_stats.time, 'sleep', lambda s: None)
        result = fetch_ncaam_stats.fetch_csv(2027)
        assert result == []
        assert get_mock.call_count == 3

    def test_max_three_attempts_on_exception(self, monkeypatch):
        get_mock = mock.Mock(side_effect=OSError('connection refused'))
        monkeypatch.setattr('requests.get', get_mock)
        monkeypatch.setattr(fetch_ncaam_stats.time, 'sleep', lambda s: None)
        result = fetch_ncaam_stats.fetch_csv(2027)
        assert result == []
        assert get_mock.call_count == 3

    def test_success_on_third_attempt(self, monkeypatch):
        resp_bad  = _mock_response(status=403, body=b'<html>blocked</html>')
        resp_good = _mock_response(status=200, body=_CSV_BODY)
        get_mock  = mock.Mock(side_effect=[resp_bad, resp_bad, resp_good])
        monkeypatch.setattr('requests.get', get_mock)
        monkeypatch.setattr(fetch_ncaam_stats.time, 'sleep', lambda s: None)
        rows = fetch_ncaam_stats.fetch_csv(2027)
        assert len(rows) == 1

    def test_logs_title_on_blocked_response(self, monkeypatch, capsys):
        body = b'<html><title>Just a moment...</title><p>CF block</p></html>'
        resp = _mock_response(status=403, body=body)
        monkeypatch.setattr('requests.get', mock.Mock(return_value=resp))
        monkeypatch.setattr(fetch_ncaam_stats.time, 'sleep', lambda s: None)
        fetch_ncaam_stats.fetch_csv(2027)
        out = capsys.readouterr().out
        assert 'Just a moment' in out


# ── _try_storage_fallback ─────────────────────────────────────────────────────

_VALID_CSV = b'Team,AdjO,AdjD,AdjT,Orank,Drank,Trank,HomeAdv\nDuke,120.0,90.0,70.0,1.1,0.9,1.0,3.5\n'


def _make_blob_mock(content=_VALID_CSV, updated_ago_secs=3600):
    blob = mock.MagicMock()
    blob.download_as_bytes.return_value = content
    blob.updated = datetime.now(timezone.utc) - timedelta(seconds=updated_ago_secs)
    blob.reload.return_value = None
    return blob


import types as _types


def _make_firebase_mocks(blob=None):
    """Return (fa_mod, fb_storage_mod, creds_mod) fake firebase_admin modules."""
    if blob is None:
        blob = _make_blob_mock()
    bucket_mock = mock.MagicMock()
    bucket_mock.blob.return_value = blob
    fa_mod            = _types.ModuleType('firebase_admin')
    fa_mod.initialize_app = mock.Mock(return_value=mock.MagicMock())
    fa_mod.delete_app     = mock.Mock()
    fa_mod.get_app        = mock.Mock(side_effect=ValueError('no app'))
    fb_storage_mod        = _types.ModuleType('firebase_admin.storage')
    fb_storage_mod.bucket = mock.Mock(return_value=bucket_mock)
    creds_mod             = _types.ModuleType('firebase_admin.credentials')
    creds_mod.Certificate = mock.Mock(return_value=mock.MagicMock())
    fa_mod.credentials    = creds_mod
    fa_mod.storage        = fb_storage_mod
    return fa_mod, fb_storage_mod, creds_mod


class TestTryStorageFallback:

    def test_skips_when_no_service_account(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setenv('FIREBASE_SERVICE_ACCOUNT', '')
        result = fetch_ncaam_stats._try_storage_fallback(str(tmp_path / 'out.csv'))
        assert result is False
        assert 'not set' in capsys.readouterr().out

    def test_downloads_and_writes_csv(self, monkeypatch, tmp_path):
        monkeypatch.setenv('FIREBASE_SERVICE_ACCOUNT', '{"type":"service_account"}')
        fa_mod, fb_storage_mod, creds_mod = _make_firebase_mocks()
        out_path = str(tmp_path / 'NCAAM-Stats.csv')
        freshness_calls = []
        monkeypatch.setattr(fetch_ncaam_stats, 'update_freshness',
                            lambda k, r, status=None: freshness_calls.append((k, r, status)))
        with mock.patch.dict('sys.modules', {
            'firebase_admin':             fa_mod,
            'firebase_admin.credentials': creds_mod,
            'firebase_admin.storage':     fb_storage_mod,
        }):
            result = fetch_ncaam_stats._try_storage_fallback(out_path)
        assert result is True
        assert os.path.exists(out_path)
        assert any(s == 'fallback_storage' for _, _, s in freshness_calls)

    def test_returns_false_when_blob_content_invalid(self, monkeypatch, tmp_path):
        monkeypatch.setenv('FIREBASE_SERVICE_ACCOUNT', '{"type":"service_account"}')
        fa_mod, fb_storage_mod, creds_mod = _make_firebase_mocks(
            blob=_make_blob_mock(content=b'<html>blocked</html>'),
        )
        out_path = str(tmp_path / 'NCAAM-Stats.csv')
        with mock.patch.dict('sys.modules', {
            'firebase_admin':             fa_mod,
            'firebase_admin.credentials': creds_mod,
            'firebase_admin.storage':     fb_storage_mod,
        }):
            result = fetch_ncaam_stats._try_storage_fallback(out_path)
        assert result is False
        assert not os.path.exists(out_path)

    def test_returns_false_on_init_exception(self, monkeypatch, tmp_path):
        monkeypatch.setenv('FIREBASE_SERVICE_ACCOUNT', '{"type":"service_account"}')
        fa_mod, fb_storage_mod, creds_mod = _make_firebase_mocks()
        fa_mod.initialize_app.side_effect = RuntimeError('auth failure')
        out_path = str(tmp_path / 'out.csv')
        with mock.patch.dict('sys.modules', {
            'firebase_admin':             fa_mod,
            'firebase_admin.credentials': creds_mod,
            'firebase_admin.storage':     fb_storage_mod,
        }):
            result = fetch_ncaam_stats._try_storage_fallback(out_path)
        assert result is False
