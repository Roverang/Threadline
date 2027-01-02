"""Outgoing email: account links and invitations.

"console" writes messages to the log, which is how development works without a mail server.
Messages carry sign-in capable links, so settings refuse it on a public https origin.
"""

import logging
import smtplib
import ssl
from email.message import EmailMessage

from app.config import get_settings

logger = logging.getLogger(__name__)

# What EMAIL_BACKEND=memory has "sent", for tests.
outbox: list[EmailMessage] = []


def send(to: str, subject: str, body: str) -> None:
    """Best effort. Runs after the response, and every message can be requested again."""
    try:
        _deliver(to, subject, body)
    except (OSError, ValueError, smtplib.SMTPException) as error:
        # Neither the address nor the link belongs in the log.
        logger.error("Could not send an email: %s", type(error).__name__)


def _deliver(to: str, subject: str, body: str) -> None:
    settings = get_settings()
    message = EmailMessage()
    message["From"] = settings.email_from
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)
    if settings.email_backend == "memory":
        outbox.append(message)
    elif settings.email_backend == "console":
        logger.warning("Email not sent (EMAIL_BACKEND=console)\nTo: %s\n%s\n%s", to, subject, body)
    else:
        context = ssl.create_default_context()
        if settings.smtp_security == "tls":
            server = smtplib.SMTP_SSL(
                settings.smtp_host, settings.smtp_port, timeout=10, context=context
            )
        else:
            server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10)
        with server:
            if settings.smtp_security == "starttls":
                server.starttls(context=context)
            if settings.smtp_username:
                server.login(settings.smtp_username, settings.smtp_password.get_secret_value())
            server.send_message(message)


def link(path: str, token: str) -> str:
    """The token goes in the fragment, which browsers send to no server and no Referer header."""
    return f"{get_settings().public_url}{path}#token={token}"


def send_verification(to: str, token: str) -> None:
    send(
        to,
        "Confirm your email address",
        "Confirm this address for your Threadline account. You will be asked to sign in.\n\n"
        f"{link('/verify-email', token)}\n\n"
        "The link works once, for 24 hours. If you did not create an account, ignore this.",
    )


def send_invitation(to: str, inviter: str, workspace: str, token: str) -> None:
    send(
        to,
        "You are invited to a Threadline workspace",
        f"{inviter} invites you to the workspace “{workspace}”. To accept, sign in or create "
        "an account with this email address:\n\n"
        f"{link('/invite', token)}\n\n"
        "The link works for seven days. If you were not expecting it, ignore this.",
    )


def send_password_reset(to: str, token: str) -> None:
    send(
        to,
        "Reset your password",
        "Choose a new password for your Threadline account:\n\n"
        f"{link('/reset-password', token)}\n\n"
        "The link works once, for one hour. If you did not ask for it, ignore this; your "
        "password is unchanged.",
    )
