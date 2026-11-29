
"""Secure SMTP email delivery for account verification and password recovery.

Supports:
- SMTP with STARTTLS (normally port 587)
- SMTP over SSL (normally port 465)
- An injected email_sender for testing or external mail providers
- Environment-based configuration
- No logging of OTPs, passwords, or email contents
"""

import os
import smtplib
import ssl
from email.message import EmailMessage
from flask import current_app


def _setting(name, default=""):
    """Read a setting from Flask config first, then environment."""
    try:
        value = current_app.config.get(name)
        if value is not None:
            return value
    except RuntimeError:
        pass

    return os.getenv(name, default)


def _as_bool(value, default=False):
    if value is None:
        return default

    if isinstance(value, bool):
        return value

    return str(value).strip().lower() in {
        "1", "true", "yes", "on", "enabled"
    }


def send_email(to, subject, text_body):
    """Send a plain-text email using the configured delivery service.

    Raises RuntimeError when SMTP is not configured.
    SMTP errors are allowed to propagate so callers can handle delivery
    failures instead of falsely reporting that an email was sent.
    """

    recipient = str(to or "").strip()
    subject = str(subject or "").strip()
    body = str(text_body or "")

    if not recipient or "@" not in recipient:
        raise ValueError("invalid_email_recipient")

    if not subject:
        raise ValueError("email_subject_required")

    if not body.strip():
        raise ValueError("email_body_required")

    # Allow tests or an external mail provider to inject delivery.
    try:
        sender = current_app.extensions.get("email_sender")
    except RuntimeError:
        sender = None

    if callable(sender):
        result = sender(
            to=recipient,
            subject=subject,
            text_body=body,
        )

        if result is False:
            raise RuntimeError("email_delivery_failed")

        return True

    host = str(_setting("SMTP_HOST", "")).strip()
    username = str(_setting("SMTP_USERNAME", "")).strip()
    password = str(_setting("SMTP_PASSWORD", ""))
    from_addr = str(
        _setting("EMAIL_FROM", username)
    ).strip()

    if not host or not from_addr:
        raise RuntimeError("smtp_not_configured")

    if username and not password:
        raise RuntimeError("smtp_password_not_configured")

    try:
        port = int(_setting("SMTP_PORT", "587"))
        timeout = float(_setting("SMTP_TIMEOUT", "20"))
    except (TypeError, ValueError):
        raise RuntimeError("invalid_smtp_configuration")

    if not 1 <= port <= 65535:
        raise RuntimeError("invalid_smtp_port")

    if timeout <= 0 or timeout > 120:
        raise RuntimeError("invalid_smtp_timeout")

    use_ssl = _as_bool(_setting("SMTP_USE_SSL", None), False)
    use_starttls = _as_bool(
        _setting("SMTP_STARTTLS", None),
        not use_ssl,
    )

    if use_ssl and use_starttls:
        raise RuntimeError(
            "configure_either_smtp_ssl_or_starttls_not_both"
        )

    message = EmailMessage()
    message["From"] = from_addr
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)

    tls_context = ssl.create_default_context()

    if use_ssl:
        with smtplib.SMTP_SSL(
            host,
            port,
            timeout=timeout,
            context=tls_context,
        ) as smtp:
            smtp.ehlo()

            if username:
                smtp.login(username, password)

            smtp.send_message(message)

    else:
        with smtplib.SMTP(
            host,
            port,
            timeout=timeout,
        ) as smtp:
            smtp.ehlo()

            if use_starttls:
                smtp.starttls(context=tls_context)
                smtp.ehlo()

            if username:
                smtp.login(username, password)

            smtp.send_message(message)

    return True
