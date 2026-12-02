
"""Secure HTTPS email delivery for Gold Scalper AI.

Primary provider:
- Resend HTTPS API.

Also supports:
- Injected email_sender for testing.
- Flask configuration and environment settings.
- Strict input validation.
- No SMTP fallback.
- No logging of passwords, OTPs, API keys, or email contents.
"""

import json
import os
import urllib.error
import urllib.request

from flask import current_app


RESEND_API_URL = "https://api.resend.com/emails"


def _setting(name, default=None):
    """Read Flask configuration first, then environment variables."""
    try:
        if name in current_app.config:
            value = current_app.config.get(name)
            if value is not None and str(value).strip():
                return value
    except RuntimeError:
        pass

    return os.getenv(name, default)


def _resend_api_key():
    """Prefer the current Render environment variable."""
    value = os.getenv("RESEND_API_KEY", "").strip()

    if value:
        return value

    try:
        value = current_app.config.get("RESEND_API_KEY", "")
        return str(value or "").strip()
    except RuntimeError:
        return ""


def _validate_address(value, setting_name):
    """Validate an email address and reject header injection."""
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


def _send_with_resend(recipient, subject, body):
    """Send an email using the Resend HTTPS API."""

    api_key = _resend_api_key()

    if not api_key:
        raise RuntimeError("resend_api_key_not_configured")

    from_addr = _validate_address(
        _setting("EMAIL_FROM", ""),
        "EMAIL_FROM",
    )

    try:
        timeout = float(_setting("RESEND_TIMEOUT", "20"))
    except (TypeError, ValueError, OverflowError) as exc:
        raise RuntimeError("invalid_resend_timeout") from exc

    if not 1 <= timeout <= 120:
        raise RuntimeError("invalid_resend_timeout")

    payload = {
        "from": from_addr,
        "to": [recipient],
        "subject": subject,
        "text": body,
    }

    request = urllib.request.Request(
        RESEND_API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(
            request,
            timeout=timeout,
        ) as response:
            response_body = response.read(100000)

            if response.status not in (200, 201, 202):
                raise RuntimeError(
                    "resend_unexpected_http_status_"
                    + str(response.status)
                )

    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            "resend_http_error_" + str(exc.code)
        ) from None

    except urllib.error.HTTPError as exc:
    try:
        error_body = exc.read(10000).decode(
            "utf-8",
            errors="replace"
        )

        try:
            error_data = json.loads(error_body)
            error_message = str(
                error_data.get("message")
                or error_data.get("error")
                or error_data
            )
        except (ValueError, TypeError):
            error_message = error_body

        # Never include API keys or authorization headers.
        error_message = error_message[:1000]

    except Exception:
        error_message = "No response details available"

    raise RuntimeError(
        "resend_http_error_"
        + str(exc.code)
        + ": "
        + error_message
    ) from None

    except TimeoutError:
        raise RuntimeError("resend_request_timed_out") from None

    try:
        result = json.loads(response_body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise RuntimeError("resend_invalid_response") from None

    if not isinstance(result, dict) or not result.get("id"):
        raise RuntimeError("resend_message_not_accepted")

    return True


def send_email(to, subject, text_body):
    """Send a plain-text email.

    A successful return means the configured provider accepted
    the message. Delivery to the recipient's inbox is not guaranteed.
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

    # Resend is the primary provider.
    # There is intentionally no SMTP fallback.
    return _send_with_resend(
        recipient,
        subject,
        body,
    )
