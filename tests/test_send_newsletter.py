"""
Tests for send_newsletter.py — growing across steps 1-6.

Step 1: post_to_beehiiv structured error handling.
"""

import json
import os
import sys
import io
import urllib.error
import unittest.mock as mock
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import send_newsletter


# ── helpers ───────────────────────────────────────────────────────────────────

def _http_error(code: int, body: dict | str) -> urllib.error.HTTPError:
    if isinstance(body, dict):
        body = json.dumps(body)
    return urllib.error.HTTPError(
        url='https://api.beehiiv.com/test',
        code=code,
        msg='Error',
        hdrs={},
        fp=io.BytesIO(body.encode()),
    )


def _patch_keys(monkeypatch):
    monkeypatch.setattr(send_newsletter, 'BEEHIIV_API_KEY',        'test-key')
    monkeypatch.setattr(send_newsletter, 'BEEHIIV_PUBLICATION_ID', 'pub-123')


# ── Step 1: post_to_beehiiv error handling ────────────────────────────────────

class TestPostToBeehiiv:

    def test_skips_when_no_keys(self, monkeypatch, capsys):
        monkeypatch.setattr(send_newsletter, 'BEEHIIV_API_KEY', '')
        monkeypatch.setattr(send_newsletter, 'BEEHIIV_PUBLICATION_ID', '')
        send_newsletter.post_to_beehiiv('subj', '<html/>', 'prev')
        out = capsys.readouterr().out
        assert 'skipping' in out

    def test_403_prints_error_annotation_and_exits(self, monkeypatch, capsys):
        _patch_keys(monkeypatch)
        monkeypatch.setattr(
            'urllib.request.urlopen',
            mock.Mock(side_effect=_http_error(403, {'errors': [{'code': 'FORBIDDEN'}]})),
        )
        with pytest.raises(SystemExit) as exc:
            send_newsletter.post_to_beehiiv('subj', '<html/>', 'prev')
        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert '::error::' in out
        assert '403' in out

    def test_error_code_included_in_annotation(self, monkeypatch, capsys):
        _patch_keys(monkeypatch)
        monkeypatch.setattr(
            'urllib.request.urlopen',
            mock.Mock(side_effect=_http_error(422, {'errors': [{'code': 'SOME_CODE'}]})),
        )
        with pytest.raises(SystemExit):
            send_newsletter.post_to_beehiiv('subj', '<html/>', 'prev')
        out = capsys.readouterr().out
        assert 'SOME_CODE' in out

    def test_enterprise_plan_error_has_explanation(self, monkeypatch, capsys):
        _patch_keys(monkeypatch)
        monkeypatch.setattr(
            'urllib.request.urlopen',
            mock.Mock(side_effect=_http_error(
                403,
                {'errors': [{'code': 'SEND_API_NOT_ENTERPRISE_PLAN'}]},
            )),
        )
        with pytest.raises(SystemExit):
            send_newsletter.post_to_beehiiv('subj', '<html/>', 'prev')
        out = capsys.readouterr().out
        assert 'Enterprise' in out
        assert 'NEWSLETTER_PROVIDER=none' in out

    def test_non_json_body_still_prints_error_and_exits(self, monkeypatch, capsys):
        _patch_keys(monkeypatch)
        monkeypatch.setattr(
            'urllib.request.urlopen',
            mock.Mock(side_effect=_http_error(500, 'Internal Server Error')),
        )
        with pytest.raises(SystemExit) as exc:
            send_newsletter.post_to_beehiiv('subj', '<html/>', 'prev')
        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert '::error::' in out
        assert '500' in out

    def test_success_prints_post_id(self, monkeypatch, capsys):
        _patch_keys(monkeypatch)
        resp_body = json.dumps({'data': {'id': 'post-abc'}}).encode()
        mock_resp = mock.MagicMock()
        mock_resp.__enter__ = mock.Mock(return_value=mock_resp)
        mock_resp.__exit__  = mock.Mock(return_value=False)
        mock_resp.read      = mock.Mock(return_value=resp_body)
        monkeypatch.setattr('urllib.request.urlopen', mock.Mock(return_value=mock_resp))
        send_newsletter.post_to_beehiiv('subj', '<html/>', 'prev')
        out = capsys.readouterr().out
        assert 'post-abc' in out

    def test_no_traceback_on_http_error(self, monkeypatch, capsys):
        """Verify the function exits cleanly without propagating the exception."""
        _patch_keys(monkeypatch)
        monkeypatch.setattr(
            'urllib.request.urlopen',
            mock.Mock(side_effect=_http_error(403, {'errors': [{'code': 'X'}]})),
        )
        monkeypatch.setattr(send_newsletter, 'GMAIL_USER', '')
        with pytest.raises(SystemExit):
            send_newsletter.post_to_beehiiv('subj', '<html/>', 'prev')
        # If the exception were re-raised, pytest would see HTTPError not SystemExit


# ── Step 2: operator email on failure ─────────────────────────────────────────

class TestEmailOperatorOnFailure:

    def _patch_smtp(self, monkeypatch):
        smtp_mock = mock.MagicMock()
        smtp_ctx  = mock.MagicMock()
        smtp_ctx.__enter__ = mock.Mock(return_value=smtp_mock)
        smtp_ctx.__exit__  = mock.Mock(return_value=False)
        monkeypatch.setattr('smtplib.SMTP_SSL', mock.Mock(return_value=smtp_ctx))
        return smtp_mock

    def _patch_creds(self, monkeypatch):
        monkeypatch.setattr(send_newsletter, 'GMAIL_USER',         'sender@example.com')
        monkeypatch.setattr(send_newsletter, 'GMAIL_APP_PASSWORD', 'pw')
        monkeypatch.setattr(send_newsletter, 'EMAIL_TO',           'operator@example.com')

    def test_skips_when_creds_missing(self, monkeypatch, capsys):
        monkeypatch.setattr(send_newsletter, 'GMAIL_USER',         '')
        monkeypatch.setattr(send_newsletter, 'GMAIL_APP_PASSWORD', '')
        monkeypatch.setattr(send_newsletter, 'EMAIL_TO',           '')
        send_newsletter._email_operator_on_failure('some reason', '<html/>')
        out = capsys.readouterr().out
        assert 'skipped' in out

    def test_sends_email_with_html_attachment(self, monkeypatch, capsys):
        import email as email_lib
        from email.header import decode_header
        self._patch_creds(monkeypatch)
        smtp_mock = self._patch_smtp(monkeypatch)
        send_newsletter._email_operator_on_failure('HTTP 403 — FORBIDDEN', '<p>body</p>')
        smtp_mock.login.assert_called_once()
        smtp_mock.sendmail.assert_called_once()
        from_addr, to_list, raw_msg = smtp_mock.sendmail.call_args.args
        assert 'operator@example.com' in to_list
        # Attachment filename is in plaintext inside the MIME headers
        assert 'newsletter_' in raw_msg
        # Subject contains the error reason (may be q/b encoded)
        parsed   = email_lib.message_from_string(raw_msg)
        subj_raw = parsed['Subject']
        subj     = ''.join(
            part.decode(enc or 'utf-8') if isinstance(part, bytes) else part
            for part, enc in decode_header(subj_raw)
        )
        assert 'HTTP 403' in subj

    def test_smtp_failure_is_non_fatal(self, monkeypatch, capsys):
        self._patch_creds(monkeypatch)
        smtp_ctx = mock.MagicMock()
        smtp_ctx.__enter__ = mock.Mock(side_effect=OSError('connection refused'))
        smtp_ctx.__exit__  = mock.Mock(return_value=False)
        monkeypatch.setattr('smtplib.SMTP_SSL', mock.Mock(return_value=smtp_ctx))
        # Should not raise
        send_newsletter._email_operator_on_failure('reason', '<html/>')
        out = capsys.readouterr().out
        assert 'failed' in out

    def test_post_failure_triggers_operator_email(self, monkeypatch, capsys):
        """post_to_beehiiv calls _email_operator_on_failure before exiting."""
        _patch_keys(monkeypatch)
        monkeypatch.setattr(
            'urllib.request.urlopen',
            mock.Mock(side_effect=_http_error(403, {'errors': [{'code': 'ERR'}]})),
        )
        email_calls = []
        monkeypatch.setattr(send_newsletter, '_email_operator_on_failure',
                            lambda reason, html, **kw: email_calls.append(reason))
        with pytest.raises(SystemExit):
            send_newsletter.post_to_beehiiv('subj', '<p>content</p>', 'prev')
        assert len(email_calls) == 1
        assert '403' in email_calls[0]


# ── Step 3: NEWSLETTER_PROVIDER=none ──────────────────────────────────────────

class TestNewsletterProviderNone:
    """main() with NEWSLETTER_PROVIDER=none: build HTML, email operator, exit 0."""

    def _mock_main_deps(self, monkeypatch):
        """Patch away Firestore and content-building so main() runs fast."""
        monkeypatch.setattr(send_newsletter, 'NEWSLETTER_PROVIDER', 'none')
        monkeypatch.setattr(send_newsletter, 'init_firestore',
                            lambda: (None, None))
        monkeypatch.setattr(send_newsletter, 'fetch_yesterday_games',
                            lambda db, d: [])
        monkeypatch.setattr(send_newsletter, 'fetch_ats_history',
                            lambda db: {})
        monkeypatch.setattr(send_newsletter, 'build_yesterday_section',
                            lambda g, d: '')
        monkeypatch.setattr(send_newsletter, 'load_picks_by_sport',
                            lambda d: ({}, []))
        monkeypatch.setattr(send_newsletter, 'build_pick_of_day',
                            lambda picks: '')
        monkeypatch.setattr(send_newsletter, 'build_upset_alerts',
                            lambda picks: '')
        monkeypatch.setattr(send_newsletter, 'build_all_sport_picks',
                            lambda by_sport, ats: '')
        monkeypatch.setattr(send_newsletter, 'build_html',
                            lambda *a: '<html>newsletter</html>')

    def test_none_provider_exits_zero(self, monkeypatch, tmp_path):
        self._mock_main_deps(monkeypatch)
        monkeypatch.setattr(send_newsletter, '_email_operator_on_failure',
                            lambda *a, **kw: None)
        preview = tmp_path / 'newsletter_preview.html'
        monkeypatch.setattr(send_newsletter.os.path, 'dirname',
                            lambda p: str(tmp_path))
        with pytest.raises(SystemExit) as exc:
            send_newsletter.main()
        assert exc.value.code == 0

    def test_none_provider_emails_operator(self, monkeypatch, tmp_path):
        self._mock_main_deps(monkeypatch)
        email_calls = []
        monkeypatch.setattr(send_newsletter, '_email_operator_on_failure',
                            lambda reason, html, **kw: email_calls.append((reason, kw)))
        monkeypatch.setattr(send_newsletter.os.path, 'dirname',
                            lambda p: str(tmp_path))
        with pytest.raises(SystemExit):
            send_newsletter.main()
        assert len(email_calls) == 1
        _, kw = email_calls[0]
        assert 'Ready for manual post' in kw.get('email_subject', '')

    def test_none_provider_does_not_call_post_to_beehiiv(self, monkeypatch, tmp_path):
        self._mock_main_deps(monkeypatch)
        monkeypatch.setattr(send_newsletter, '_email_operator_on_failure',
                            lambda *a, **kw: None)
        post_calls = []
        monkeypatch.setattr(send_newsletter, 'post_to_beehiiv',
                            lambda *a: post_calls.append(a))
        monkeypatch.setattr(send_newsletter.os.path, 'dirname',
                            lambda p: str(tmp_path))
        with pytest.raises(SystemExit):
            send_newsletter.main()
        assert post_calls == []

    def test_email_subject_override_on_none_path(self, monkeypatch):
        """_email_operator_on_failure respects email_subject kwarg."""
        monkeypatch.setattr(send_newsletter, 'GMAIL_USER',         'u@example.com')
        monkeypatch.setattr(send_newsletter, 'GMAIL_APP_PASSWORD', 'pw')
        monkeypatch.setattr(send_newsletter, 'EMAIL_TO',           'op@example.com')
        smtp_mock = mock.MagicMock()
        smtp_ctx  = mock.MagicMock()
        smtp_ctx.__enter__ = mock.Mock(return_value=smtp_mock)
        smtp_ctx.__exit__  = mock.Mock(return_value=False)
        monkeypatch.setattr('smtplib.SMTP_SSL', mock.Mock(return_value=smtp_ctx))
        import email as email_lib
        from email.header import decode_header
        send_newsletter._email_operator_on_failure(
            'intentionally skipped',
            '<html/>',
            email_subject='[Newsletter] Ready for manual post 2026-12-30',
        )
        _, _, raw_msg = smtp_mock.sendmail.call_args.args
        parsed = email_lib.message_from_string(raw_msg)
        subj   = ''.join(
            part.decode(enc or 'utf-8') if isinstance(part, bytes) else part
            for part, enc in decode_header(parsed['Subject'])
        )
        assert 'Ready for manual post' in subj
        assert 'failed' not in subj


# ── Step 5: no unconditional sleep ────────────────────────────────────────────

class TestNoUnconditionalSleep:
    """main() must not call time.sleep() before Firestore reads."""

    def test_main_does_not_sleep_before_firestore(self, monkeypatch, tmp_path):
        monkeypatch.setattr(send_newsletter, 'NEWSLETTER_PROVIDER', 'none')
        monkeypatch.setattr(send_newsletter, 'init_firestore',          lambda: (None, None))
        monkeypatch.setattr(send_newsletter, 'fetch_yesterday_games',   lambda db, d: [])
        monkeypatch.setattr(send_newsletter, 'fetch_ats_history',       lambda db: {})
        monkeypatch.setattr(send_newsletter, 'build_yesterday_section', lambda g, d: '')
        monkeypatch.setattr(send_newsletter, 'load_picks_by_sport',     lambda d: ({}, []))
        monkeypatch.setattr(send_newsletter, 'build_pick_of_day',       lambda p: '')
        monkeypatch.setattr(send_newsletter, 'build_upset_alerts',      lambda p: '')
        monkeypatch.setattr(send_newsletter, 'build_all_sport_picks',   lambda b, a: '')
        monkeypatch.setattr(send_newsletter, 'build_html',              lambda *a: '<html/>')
        monkeypatch.setattr(send_newsletter, '_email_operator_on_failure', lambda *a, **kw: None)
        monkeypatch.setattr(send_newsletter.os.path, 'dirname',         lambda p: str(tmp_path))

        import time as time_mod
        sleep_calls = []
        monkeypatch.setattr(time_mod, 'sleep', lambda s: sleep_calls.append(s))

        with pytest.raises(SystemExit):
            send_newsletter.main()

        assert sleep_calls == [], f'Unexpected sleep calls: {sleep_calls}'


# ── Step 6: idempotency sent record ───────────────────────────────────────────

class TestSentRecord:
    """_write_sent_record and integration: written only after a successful post."""

    def test_write_sent_record_calls_firestore_set(self, monkeypatch):
        doc_mock = mock.MagicMock()
        coll_mock = mock.MagicMock()
        coll_mock.document.return_value = doc_mock
        db_mock = mock.MagicMock()
        db_mock.collection.return_value = coll_mock
        send_newsletter._write_sent_record(db_mock, '2026-12-30')
        db_mock.collection.assert_called_once_with('newsletters')
        coll_mock.document.assert_called_once_with('2026-12-30')
        doc_mock.set.assert_called_once()
        _, kwargs = doc_mock.set.call_args
        assert kwargs.get('merge') is True

    def test_write_sent_record_skips_when_db_none(self):
        # Must not raise when db is None
        send_newsletter._write_sent_record(None, '2026-12-30')

    def test_write_sent_record_non_fatal_on_exception(self, monkeypatch, capsys):
        db_mock = mock.MagicMock()
        db_mock.collection.side_effect = RuntimeError('quota exceeded')
        send_newsletter._write_sent_record(db_mock, '2026-12-30')
        out = capsys.readouterr().out
        assert 'sent record' in out

    def _mock_main_full(self, monkeypatch, tmp_path, provider='beehiiv'):
        monkeypatch.setattr(send_newsletter, 'NEWSLETTER_PROVIDER', provider)
        monkeypatch.setattr(send_newsletter, 'init_firestore',          lambda: (mock.MagicMock(), None))
        monkeypatch.setattr(send_newsletter, 'fetch_yesterday_games',   lambda db, d: [])
        monkeypatch.setattr(send_newsletter, 'fetch_ats_history',       lambda db: {})
        monkeypatch.setattr(send_newsletter, 'build_yesterday_section', lambda g, d: '')
        monkeypatch.setattr(send_newsletter, 'load_picks_by_sport',     lambda d: ({}, []))
        monkeypatch.setattr(send_newsletter, 'build_pick_of_day',       lambda p: '')
        monkeypatch.setattr(send_newsletter, 'build_upset_alerts',      lambda p: '')
        monkeypatch.setattr(send_newsletter, 'build_all_sport_picks',   lambda b, a: '')
        monkeypatch.setattr(send_newsletter, 'build_html',              lambda *a: '<html/>')
        monkeypatch.setattr(send_newsletter.os.path, 'dirname',         lambda p: str(tmp_path))

    def test_sent_record_written_after_successful_post(self, monkeypatch, tmp_path):
        self._mock_main_full(monkeypatch, tmp_path)
        # post_to_beehiiv succeeds (returns normally)
        monkeypatch.setattr(send_newsletter, 'post_to_beehiiv', lambda *a, **kw: None)
        record_calls = []
        monkeypatch.setattr(send_newsletter, '_write_sent_record',
                            lambda db, d: record_calls.append(d))
        send_newsletter.main()
        assert len(record_calls) == 1

    def test_sent_record_not_written_on_post_failure(self, monkeypatch, tmp_path):
        self._mock_main_full(monkeypatch, tmp_path)
        # post_to_beehiiv raises SystemExit(1) to simulate failure
        monkeypatch.setattr(send_newsletter, 'post_to_beehiiv',
                            lambda *a, **kw: (_ for _ in ()).throw(SystemExit(1)))
        record_calls = []
        monkeypatch.setattr(send_newsletter, '_write_sent_record',
                            lambda db, d: record_calls.append(d))
        with pytest.raises(SystemExit) as exc:
            send_newsletter.main()
        assert exc.value.code == 1
        assert record_calls == []

    def test_sent_record_not_written_on_none_provider(self, monkeypatch, tmp_path):
        self._mock_main_full(monkeypatch, tmp_path, provider='none')
        monkeypatch.setattr(send_newsletter, '_email_operator_on_failure', lambda *a, **kw: None)
        record_calls = []
        monkeypatch.setattr(send_newsletter, '_write_sent_record',
                            lambda db, d: record_calls.append(d))
        with pytest.raises(SystemExit) as exc:
            send_newsletter.main()
        assert exc.value.code == 0
        assert record_calls == []


# ── Step 10: per-sport staleness degradation ──────────────────────────────────

class TestStaleSports:
    """_stale_sports() returns a note for each sport exceeding its threshold."""

    def _write_freshness(self, tmp_path, entries: dict) -> str:
        import json as _json
        p = str(tmp_path / 'data-freshness.json')
        with open(p, 'w') as f:
            _json.dump(entries, f)
        return p

    def _ts(self, hours_ago: float) -> str:
        t = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
        return t.strftime('%Y-%m-%dT%H:%M:%SZ')

    def test_fresh_sport_not_stale(self, tmp_path):
        p = self._write_freshness(tmp_path, {
            'nba_stats': {'lastSuccessAt': self._ts(1), 'rows': 30, 'status': 'ok'},
        })
        result = send_newsletter._stale_sports(p)
        assert 'NBA' not in result

    def test_nba_stale_at_49h(self, tmp_path):
        p = self._write_freshness(tmp_path, {
            'nba_stats': {'lastSuccessAt': self._ts(49), 'rows': 30, 'status': 'ok'},
        })
        result = send_newsletter._stale_sports(p)
        assert 'NBA' in result
        assert 'paused' in result['NBA']

    def test_nhl_stale_threshold_48h(self, tmp_path):
        p = self._write_freshness(tmp_path, {
            'nhl_stats': {'lastSuccessAt': self._ts(49), 'rows': 32, 'status': 'ok'},
        })
        result = send_newsletter._stale_sports(p)
        assert 'NHL' in result

    def test_ncaam_stale_threshold_48h(self, tmp_path):
        p = self._write_freshness(tmp_path, {
            'ncaam_stats': {'lastSuccessAt': self._ts(50), 'rows': 300, 'status': 'ok'},
        })
        assert 'NCAAM' in send_newsletter._stale_sports(p)

    def test_nfl_threshold_is_8_days(self, tmp_path):
        # 7 days = 168h: should NOT be stale for NFL
        p1 = self._write_freshness(tmp_path, {
            'nfl_stats': {'lastSuccessAt': self._ts(168), 'rows': 32, 'status': 'ok'},
        })
        assert 'NFL' not in send_newsletter._stale_sports(p1)
        # 9 days = 216h: should be stale
        p2 = self._write_freshness(tmp_path, {
            'nfl_stats': {'lastSuccessAt': self._ts(216), 'rows': 32, 'status': 'ok'},
        })
        assert 'NFL' in send_newsletter._stale_sports(p2)

    def test_missing_freshness_file_returns_empty(self, tmp_path):
        result = send_newsletter._stale_sports(str(tmp_path / 'nonexistent.json'))
        assert result == {}

    def test_missing_last_success_at_not_flagged(self, tmp_path):
        """Sport with no timestamp at all should not be flagged as stale."""
        p = self._write_freshness(tmp_path, {
            'nba_stats': {'rows': 30, 'status': 'ok'},   # no timestamp
        })
        result = send_newsletter._stale_sports(p)
        assert 'NBA' not in result


class TestBuildStaleNotesHtml:
    def test_empty_list_returns_empty_string(self):
        assert send_newsletter._build_stale_notes_html([]) == ''

    def test_single_note_included(self):
        html = send_newsletter._build_stale_notes_html(['NBA picks paused'])
        assert 'NBA picks paused' in html

    def test_multiple_notes(self):
        html = send_newsletter._build_stale_notes_html(['NBA picks paused', 'NHL picks paused'])
        assert 'NBA' in html
        assert 'NHL' in html


class TestStaleIntegration:
    """main() drops stale sports from picks and treats all-stale as picks_count=0."""

    def _mock_main_full(self, monkeypatch, tmp_path, provider='beehiiv',
                        by_sport=None, freshness_path=None):
        monkeypatch.setattr(send_newsletter, 'NEWSLETTER_PROVIDER', provider)
        monkeypatch.setattr(send_newsletter, 'init_firestore', lambda: (mock.MagicMock(), None))
        monkeypatch.setattr(send_newsletter, 'fetch_yesterday_games', lambda db, d: [])
        monkeypatch.setattr(send_newsletter, 'fetch_ats_history', lambda db: {})
        monkeypatch.setattr(send_newsletter, 'build_yesterday_section', lambda g, d: '')
        monkeypatch.setattr(send_newsletter, 'load_picks_by_sport',
                            lambda d: (by_sport or {}, []))
        monkeypatch.setattr(send_newsletter, 'build_pick_of_day', lambda p: '')
        monkeypatch.setattr(send_newsletter, 'build_upset_alerts', lambda p: '')
        monkeypatch.setattr(send_newsletter, 'build_all_sport_picks', lambda b, a: '')
        monkeypatch.setattr(send_newsletter, 'build_html', lambda *a: '<html/>')
        monkeypatch.setattr(send_newsletter.os.path, 'dirname', lambda p: str(tmp_path))
        if freshness_path:
            monkeypatch.setattr(send_newsletter, '_FRESHNESS_PATH_NL', freshness_path)
        else:
            monkeypatch.setattr(send_newsletter, '_FRESHNESS_PATH_NL',
                                str(tmp_path / 'nonexistent.json'))

    def test_stale_sport_excluded_from_by_sport(self, monkeypatch, tmp_path):
        import json as _j
        p = str(tmp_path / 'freshness.json')
        ts_old = (datetime.now(timezone.utc) - timedelta(hours=100)).strftime('%Y-%m-%dT%H:%M:%SZ')
        with open(p, 'w') as f:
            _j.dump({'nba_stats': {'lastSuccessAt': ts_old, 'rows': 30, 'status': 'ok'}}, f)

        by_sport_data = {'NBA': [{'gameId': 'g1'}], 'NFL': [{'gameId': 'g2'}]}
        self._mock_main_full(monkeypatch, tmp_path, by_sport=by_sport_data, freshness_path=p)
        monkeypatch.setattr(send_newsletter, 'post_to_beehiiv', lambda *a, **kw: None)
        monkeypatch.setattr(send_newsletter, '_write_sent_record', lambda db, d: None)
        captured_by_sport = {}

        def _mock_build(by_sport, ats):
            captured_by_sport.update(by_sport)
            return ''
        monkeypatch.setattr(send_newsletter, 'build_all_sport_picks', _mock_build)
        send_newsletter.main()
        assert 'NBA' not in captured_by_sport
        assert 'NFL' in captured_by_sport

    def test_all_stale_gives_zero_picks_count(self, monkeypatch, tmp_path):
        import json as _j
        p = str(tmp_path / 'freshness.json')
        ts_old = (datetime.now(timezone.utc) - timedelta(hours=100)).strftime('%Y-%m-%dT%H:%M:%SZ')
        with open(p, 'w') as f:
            _j.dump({'nba_stats': {'lastSuccessAt': ts_old, 'rows': 30, 'status': 'ok'}}, f)

        by_sport_data = {'NBA': [{'gameId': 'g1'}]}
        self._mock_main_full(monkeypatch, tmp_path, by_sport=by_sport_data, freshness_path=p)

        preview_texts = []
        def _mock_post(subject, html, preview, omitted_sports=None):
            preview_texts.append(preview)
        monkeypatch.setattr(send_newsletter, 'post_to_beehiiv', _mock_post)
        monkeypatch.setattr(send_newsletter, '_write_sent_record', lambda db, d: None)
        send_newsletter.main()
        # picks_count should be 0 since NBA was the only sport and it's stale
        assert any('0 picks' in t for t in preview_texts)
