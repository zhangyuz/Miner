import json
import logging
import os
import smtplib
import ssl
from datetime import datetime, timezone
from email.message import EmailMessage
from typing import Any, Dict, List, Optional, Tuple

from detonator import get_logger
from fastapi import WebSocket

from .clock import utc_text

_l = get_logger('Utils', logging.DEBUG)


async def send_message(websocket: WebSocket, client_id: str, type: str, message: Dict[str, Any]):
    try:
        d = message.copy()
        d['type'] = type
        # Keep a caller-supplied timestamp; otherwise stamp the send time.
        d.setdefault('timestamp', utc_text())
        text = json.dumps(d)
        _l.debug('%s <- %s', client_id, text)
        await websocket.send_text(text)
    except Exception as e:
        _l.error('%s <- %s', client_id, e)
        raise Exception(f'Failed to send {message} to {client_id}') from e


app_password = os.environ.get('MAIL_SENDER_PWD', '')
mail_sender = os.environ.get('MAIL_SENDER', '')
mail_receivers = [r.strip()
                  for r in os.environ.get('MAIL_RECEIVERS', '').split(',')]


def send_email(message: Dict[str, Any], html_body: Optional[str] = None,
               attachments: Optional[List[Tuple[str, str]]] = None, subject: Optional[str] = None):
    """Sends an email using a Gmail account with an App Password.

    Args:
        message: Summary payload, sent as JSON in the plain-text part.
        html_body: Optional HTML alternative for the body.
        attachments: Optional ``(filename, html_text)`` pairs attached as text/html files.
        subject: Optional subject; defaults to ``Signal @ <now>``.

    Returns:
        True once the SMTP server accepted the message, False otherwise.
    """

    if not message:
        return False

    _l.debug(message)

    if (not app_password) or (not mail_sender) or (not mail_receivers):
        _l.error(
            'No credentials provided. check "MAIL_SENDER_PWD", "MAIL_SENDER", "MAIL_RECEIVERS"')
        return False

    msg = EmailMessage()
    msg['Subject'] = subject or f'Signal @ {datetime.now(timezone.utc).astimezone():%Y-%m-%d %H:%M:%S %Z}'
    msg['From'] = 'Miner'
    msg['To'] = ', '.join(mail_receivers)
    msg.set_content(json.dumps(message))
    if html_body:
        msg.add_alternative(html_body, subtype='html')
    for filename, content in attachments or []:
        msg.add_attachment(content.encode('utf-8'), maintype='text', subtype='html',
                           filename=filename)

    # Create a secure SSL context
    context = ssl.create_default_context()
    try:
        # Connect to the SMTP server and send the email
        with smtplib.SMTP_SSL('smtp.gmail.com', 465, context=context) as server:
            server.login(mail_sender, app_password)
            server.sendmail(mail_sender, mail_receivers, msg.as_string())
            _l.debug('Email sent to %s', mail_receivers)
        _l.info('Email sent successfully! ✅')
        return True
    except Exception:  # pylint: disable=broad-exception-caught
        _l.exception('Failed to send email ❌')
        return False
