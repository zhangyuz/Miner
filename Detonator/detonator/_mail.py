import os
import smtplib
import ssl
from collections.abc import Callable
from email.message import EmailMessage

from ._log import get_logger

_logger = get_logger('mail')
SMTP_TIMEOUT_S = 30


def _send(subject: str, fill: Callable[[EmailMessage], None], receivers: list[str]) -> bool:
    """Build (``fill`` sets the body) and send one message through Gmail (credentials from env
    ``MAIL_SENDER``/``MAIL_SENDER_PWD``). Never raises: a message that cannot be built (e.g. a line
    break in the subject) or sent returns False. Once the server accepted the message it returns
    True, even if closing the session fails afterwards (a False would make callers send it again)."""
    sender = os.environ.get('MAIL_SENDER', '')
    password = os.environ.get('MAIL_SENDER_PWD', '')
    receivers = [r.strip() for r in receivers if r.strip()]
    if not (sender and password and receivers):
        _logger.error('Email not sent: MAIL_SENDER, MAIL_SENDER_PWD or receivers missing')
        return False
    accepted = False
    try:
        msg = EmailMessage()
        msg['Subject'] = subject
        msg['From'] = 'Miner'
        msg['To'] = ', '.join(receivers)
        fill(msg)
        with smtplib.SMTP_SSL('smtp.gmail.com', 465, context=ssl.create_default_context(),
                              timeout=SMTP_TIMEOUT_S) as server:
            server.login(sender, password)
            refused = server.sendmail(sender, receivers, msg.as_string())
            accepted = True
            if refused:
                _resend_to_refused(server, sender, list(refused), msg.as_string(), len(receivers))
    except Exception as exc:  # pylint: disable=broad-exception-caught
        if not accepted:
            _logger.error('Failed to send email %r: %s', subject, type(exc).__name__)
            return False
        _logger.warning('Email %r accepted; closing the SMTP session failed: %s', subject,
                        type(exc).__name__)
    _logger.info('Email sent to %d receiver(s): %s', len(receivers), subject)
    return True


def _resend_to_refused(server: smtplib.SMTP, sender: str, refused: list[str], message: str, total: int) -> None:
    """Once more, alone, to receivers the server refused while it accepted others. A second refusal is only
    logged: reporting the mail as unsent would make callers send it to the others again."""
    try:
        still_refused = len(server.sendmail(sender, refused, message))
    except smtplib.SMTPException:
        still_refused = len(refused)
    if still_refused:
        _logger.error('Email refused for %d of %d receivers', still_refused, total)


def send_plain_email(subject: str, body: str, receivers: list[str]) -> bool:
    """Send a plain-text email through Gmail (credentials from env ``MAIL_SENDER``/``MAIL_SENDER_PWD``).

    Returns True once the SMTP server accepted the message; False when credentials or receivers
    are missing (nothing is sent), the message cannot be built, or sending failed. Addresses are
    never logged.
    """
    return _send(subject, lambda msg: msg.set_content(body), receivers)


def send_html_email(subject: str, text: str, html: str, receivers: list[str]) -> bool:
    """Like ``send_plain_email``, as multipart/alternative: ``text`` (plain) and ``html``.

    The caller escapes ``html``; mail clients show the HTML part and fall back to the text part.
    """
    def fill(msg: EmailMessage) -> None:
        msg.set_content(text)
        msg.add_alternative(html, subtype='html')
    return _send(subject, fill, receivers)
