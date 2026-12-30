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
                            lambda reason, html: email_calls.append(reason))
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
        monkeypatch.setattr(send_newsletter, 'post_to_beehiiv', lambda *a: None)
        record_calls = []
        monkeypatch.setattr(send_newsletter, '_write_sent_record',
                            lambda db, d: record_calls.append(d))
        send_newsletter.main()
        assert len(record_calls) == 1

    def test_sent_record_not_written_on_post_failure(self, monkeypatch, tmp_path):
        self._mock_main_full(monkeypatch, tmp_path)
        # post_to_beehiiv raises SystemExit(1) to simulate failure
        monkeypatch.setattr(send_newsletter, 'post_to_beehiiv',
                            lambda *a: (_ for _ in ()).throw(SystemExit(1)))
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
