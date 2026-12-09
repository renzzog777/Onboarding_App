"""
mailer.py
Sends the app's own emails (IT Workspace temporary passwords) through the
SMTP account already set up for Ping Monitor in data/ping/config.json
(smtp_server, smtp_port, email_sender, email_password). Nothing else is read
from that file.
"""
import re
import smtplib
from email.message import EmailMessage
from email.utils import formataddr

from pingmon import common

FROM_NAME = "SDS IT Tools"


class MailError(Exception):
    """The email could not be sent; the message says why, without secrets."""


def send(to, subject, body):
    try:
        config = common.load_config()
    except (OSError, ValueError) as e:
        raise MailError("the email settings (data/ping/config.json) could not be read") from e
    sender, password = config.get("email_sender"), config.get("email_password")
    if not (sender and password and config.get("smtp_server")):
        raise MailError("no email account is set up in data/ping/config.json")
    if not to or re.search(r"[\r\n]", to + subject):
        raise MailError("invalid recipient or subject")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((FROM_NAME, sender))
    msg["To"] = to
    msg.set_content(body)
    try:
        with smtplib.SMTP(config["smtp_server"], config["smtp_port"],
                          timeout=config.get("smtp_timeout_seconds") or 20) as server:
            server.starttls()
            server.login(sender, password)
            server.send_message(msg)
    except (OSError, smtplib.SMTPException) as e:
        raise MailError(f"the mail server refused or could not be reached ({type(e).__name__})") from e
