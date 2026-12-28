"""send_plain_email: SMTP is always mocked; nothing is ever sent."""
import email
import email.policy
import os
import smtplib
from unittest import TestCase
from unittest.mock import patch

from detonator import send_plain_email

CREDS = {'MAIL_SENDER': 'sender@example.com', 'MAIL_SENDER_PWD': 'app-password'}


class SendPlainEmailTest(TestCase):
    @patch.dict(os.environ, CREDS, clear=True)
    @patch('detonator._mail.smtplib.SMTP_SSL')
    def test_sends_plain_text_to_receivers(self, ssl_cls):
        server = ssl_cls.return_value.__enter__.return_value
        server.sendmail.return_value = {}

        ok = send_plain_email('Intel: x down', 'last ok 10:00', ['a@example.com', ' ', 'b@example.com'])

        self.assertTrue(ok)
        self.assertEqual(ssl_cls.call_args.args[:2], ('smtp.gmail.com', 465))
        self.assertEqual(ssl_cls.call_args.kwargs['timeout'], 30)   # a hung server cannot block a worker
        server.login.assert_called_once_with('sender@example.com', 'app-password')
        sender, receivers, raw = server.sendmail.call_args.args
        self.assertEqual(sender, 'sender@example.com')
        self.assertEqual(receivers, ['a@example.com', 'b@example.com'])
        msg = email.message_from_string(raw)
        self.assertEqual(msg['Subject'], 'Intel: x down')
        self.assertEqual(msg.get_content_type(), 'text/plain')
        self.assertIn('last ok 10:00', msg.get_payload(decode=True).decode())

    @patch.dict(os.environ, {}, clear=True)
    @patch('detonator._mail.smtplib.SMTP_SSL')
    def test_missing_credentials_returns_false_without_connecting(self, ssl_cls):
        self.assertFalse(send_plain_email('s', 'b', ['a@example.com']))
        ssl_cls.assert_not_called()

    @patch.dict(os.environ, CREDS, clear=True)
    @patch('detonator._mail.smtplib.SMTP_SSL')
    def test_no_receivers_returns_false(self, ssl_cls):
        self.assertFalse(send_plain_email('s', 'b', ['', '  ']))
        ssl_cls.assert_not_called()

    @patch.dict(os.environ, CREDS, clear=True)
    @patch('detonator._mail.smtplib.SMTP_SSL')
    def test_smtp_error_returns_false(self, ssl_cls):
        ssl_cls.return_value.__enter__.return_value.login.side_effect = \
            smtplib.SMTPAuthenticationError(535, b'bad credentials')
        self.assertFalse(send_plain_email('s', 'b', ['a@example.com']))


class RefusedReceiverTest(TestCase):
    """The server takes a message when at least one receiver is accepted; the others must not be forgotten."""

    def send(self, *refusals):
        with patch.dict(os.environ, CREDS, clear=True), patch('detonator._mail.smtplib.SMTP_SSL') as ssl_cls:
            server = ssl_cls.return_value.__enter__.return_value
            server.sendmail.side_effect = refusals
            return send_plain_email('s', 'b', ['a@example.com', 'b@example.com']), server.sendmail.call_args_list

    def test_a_refused_receiver_is_tried_once_more_alone(self):
        ok, calls = self.send({'b@example.com': (450, b'later')}, {})
        self.assertTrue(ok)
        self.assertEqual([c.args[1] for c in calls], [['a@example.com', 'b@example.com'], ['b@example.com']])

    def test_a_receiver_refused_twice_is_logged_without_the_address(self):
        refused = smtplib.SMTPRecipientsRefused({'b@example.com': (550, b'no')})
        with self.assertLogs('mail', 'ERROR') as logs:
            ok, _ = self.send({'b@example.com': (450, b'later')}, refused)
        self.assertTrue(ok)
        self.assertIn('1 of 2 receivers', logs.output[0])
        self.assertNotIn('b@example.com', ''.join(logs.output))


class AcceptedThenQuitFailsTest(TestCase):
    """Gmail accepted the message; only closing the session failed. Reporting False would make the
    caller send the same mail again (review_C M3)."""

    @patch.dict(os.environ, CREDS, clear=True)
    @patch('detonator._mail.smtplib.SMTP_SSL')
    def test_quit_failure_after_sendmail_still_counts_as_sent(self, ssl_cls):
        for error in (smtplib.SMTPResponseException(421, b'closing'), TimeoutError('quit timed out'),
                      smtplib.SMTPServerDisconnected('gone')):
            with self.subTest(error=type(error).__name__):
                ssl_cls.return_value.__exit__.side_effect = error
                self.assertTrue(send_plain_email('s', 'b', ['a@example.com']))

    @patch.dict(os.environ, CREDS, clear=True)
    @patch('detonator._mail.smtplib.SMTP_SSL')
    def test_sendmail_failure_is_not_sent(self, ssl_cls):
        server = ssl_cls.return_value.__enter__.return_value
        server.sendmail.return_value = {}
        server.sendmail.side_effect = smtplib.SMTPRecipientsRefused({'a@example.com': (550, b'no')})
        ssl_cls.return_value.__exit__.side_effect = smtplib.SMTPServerDisconnected('gone')
        self.assertFalse(send_plain_email('s', 'b', ['a@example.com']))


class SendHtmlEmailTest(TestCase):
    @patch.dict(os.environ, CREDS, clear=True)
    @patch('detonator._mail.smtplib.SMTP_SSL')
    def test_sends_multipart_alternative(self, ssl_cls):
        from detonator import send_html_email
        server = ssl_cls.return_value.__enter__.return_value
        server.sendmail.return_value = {}

        ok = send_html_email('【突发】美联储降息', '纯文本 正文', '<p>网页 正文</p>',
                             ['a@example.com', ' ', 'b@example.com'])

        self.assertTrue(ok)
        self.assertEqual(ssl_cls.call_args.kwargs['timeout'], 30)
        sender, receivers, raw = server.sendmail.call_args.args
        self.assertEqual(sender, 'sender@example.com')
        self.assertEqual(receivers, ['a@example.com', 'b@example.com'])
        msg = email.message_from_string(raw, policy=email.policy.default)
        self.assertEqual(msg['Subject'], '【突发】美联储降息')
        self.assertEqual(msg.get_content_type(), 'multipart/alternative')
        parts = {p.get_content_type(): p.get_content() for p in msg.iter_parts()}
        self.assertEqual(set(parts), {'text/plain', 'text/html'})
        self.assertIn('纯文本 正文', parts['text/plain'])
        self.assertIn('<p>网页 正文</p>', parts['text/html'])

    @patch.dict(os.environ, {}, clear=True)
    @patch('detonator._mail.smtplib.SMTP_SSL')
    def test_missing_credentials_returns_false_without_connecting(self, ssl_cls):
        from detonator import send_html_email
        self.assertFalse(send_html_email('s', 't', '<p>h</p>', ['a@example.com']))
        ssl_cls.assert_not_called()

    @patch.dict(os.environ, CREDS, clear=True)
    @patch('detonator._mail.smtplib.SMTP_SSL')
    def test_smtp_error_returns_false(self, ssl_cls):
        from detonator import send_html_email
        ssl_cls.return_value.__enter__.return_value.sendmail.side_effect = smtplib.SMTPException('x')
        self.assertFalse(send_html_email('s', 't', '<p>h</p>', ['a@example.com']))


class BadHeaderTest(TestCase):
    """A subject that cannot be a header never raises: the old contract is 'returns False'."""

    @patch.dict(os.environ, {}, clear=True)
    @patch('detonator._mail.smtplib.SMTP_SSL')
    def test_bad_subject_without_credentials_returns_false(self, ssl_cls):
        from detonator import send_html_email
        self.assertFalse(send_plain_email('a\nBcc: x@example.com', 'b', ['a@example.com']))
        self.assertFalse(send_html_email('a\r\nb', 't', '<p>h</p>', ['a@example.com']))
        ssl_cls.assert_not_called()

    @patch.dict(os.environ, CREDS, clear=True)
    @patch('detonator._mail.smtplib.SMTP_SSL')
    def test_bad_subject_with_credentials_returns_false(self, ssl_cls):
        from detonator import send_html_email
        self.assertFalse(send_plain_email('a\nBcc: x@example.com', 'b', ['a@example.com']))
        self.assertFalse(send_html_email('a\r\nb', 't', '<p>h</p>', ['a@example.com']))
        ssl_cls.assert_not_called()
