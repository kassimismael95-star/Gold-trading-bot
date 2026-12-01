
"""Secure SMTP email delivery for Gold Scalper AI.

Supports:
- SMTP with STARTTLS.
- SMTP over SSL.
- Injected email_sender for testing or external providers.
- Flask configuration and environment-based settings.
- Strict configuration validation.
- No logging of passwords, OTPs, or email contents.
"""

import math
import os
import smtplib
import ssl

from email.message import EmailMessage
from flask import current_app


def _setting(name, default=None):
    """Read Flask configuration first, then environment variables."""
    try:
        if name in current_app.config:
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

    normalized = str(value).strip().lower()

    if normalized in {"1", "true", "yes", "on", "enabled"}:
        return True

    if normalized in {"0", "false", "no", "off", "disabled"}:
        return False

    raise RuntimeError("invalid_boolean_email_setting")


def _validate_address(value, setting_name):
    """Validate a basic email address and reject header injection."""
    address = str(value or "").strip()

    if (
        not address
        or "\r" in address
        or "\n" in address
        or address.count("@") != 1
        or " " in address
    ):
        raise ValueError(setting_name + "_invalid")

    local, domain = address.rsplit("@", 1)

    if (
        not local
        or not domain
        or "." not in domain
        or domain.startswith(".")
        or domain.endswith(".")
    ):
        raise ValueError(setting_name + "_invalid")

    return address


def _get_sender():
    """Return an optional injected email provider."""
    try:
        sender = current_app.extensions.get("email_sender")
        return sender if callable(sender) else None
    except RuntimeError:
        return None


def send_email(to, subject, text_body):
    """Send a plain-text email.

    Raises an exception when delivery fails. A successful return means
    the configured provider accepted the message for delivery.
    """

    recipient = _validate_address(to, "recipient")

    subject = str(subject or "").strip()
    body = str(text_body or "")

    if not subject:
        raise ValueError("email_subject_required")

    if "\r" in subject or "\n" in subject:
        raise ValueError("invalid_email_subject")

    if not body.strip():
        raise ValueError("email_body_required")

    if len(subject) > 200:
        raise ValueError("email_subject_too_long")

    if len(body) > 100000:
        raise ValueError("email_body_too_large")

    # Testing or externally configured provider.
    sender = _get_sender()

    if sender is not None:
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

    from_addr = _validate_address(
        _setting("EMAIL_FROM", username),
        "EMAIL_FROM",
    )

    if not host:
        raise RuntimeError("smtp_host_not_configured")

    if not username and password:
        raise RuntimeError("smtp_username_required")

    if username and not password:
        raise RuntimeError("smtp_password_not_configured")

    try:
        port = int(_setting("SMTP_PORT", "587"))
        timeout = float(_setting("SMTP_TIMEOUT", "20"))
    except (TypeError, ValueError, OverflowError) as exc:
        raise RuntimeError("invalid_smtp_configuration") from exc

    if not 1 <= port <= 65535:
        raise RuntimeError("invalid_smtp_port")

    if not math.isfinite(timeout) or not 1 <= timeout <= 120:
        raise RuntimeError("invalid_smtp_timeout")

    use_ssl = _as_bool(
        _setting("SMTP_USE_SSL", None),
        False,
    )

    use_starttls = _as_bool(
        _setting("SMTP_STARTTLS", None),
        not use_ssl,
    )

    if use_ssl and use_starttls:
        raise RuntimeError(
            "configure_either_smtp_ssl_or_starttls_not_both"
        )

    if not use_ssl and not use_starttls:
        raise RuntimeError(
            "smtp_tls_required"
        )

    message = EmailMessage()
    message["From"] = from_addr
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)

    tls_context = ssl.create_default_context()

    if use_ssl:
        with smtplib.SMTP_SSL(
            host=host,
            port=port,
            timeout=timeout,
            context=tls_context,
        ) as smtp:
            smtp.ehlo()

            if username:
                smtp.login(username, password)

            smtp.send_message(message)

    else:
        with smtplib.SMTP(
            host=host,
            port=port,
            timeout=timeout,
        ) as smtp:
            smtp.ehlo()
            smtp.starttls(context=tls_context)
            smtp.ehlo()

            if username:
                smtp.login(username, password)

            smtp.send_message(message)

    return True
