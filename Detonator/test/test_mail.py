"""send_plain_email: SMTP is always mocked; nothing is ever sent."""
import email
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
