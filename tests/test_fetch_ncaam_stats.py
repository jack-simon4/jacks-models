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
