
"""Secure HTTPS email delivery for Gold Scalper AI."""

import json
import os
import urllib.error
import urllib.request

from flask import current_app

RESEND_API_URL = "https://api.resend.com/emails"


def _setting(name, default=None):
    try:
        value = current_app.config.get(name)
        if value is not None and str(value).strip():
            return value
    except RuntimeError:
        pass

    return os.getenv(name, default)


def _resend_api_key():
    value = os.getenv("RESEND_API_KEY", "").strip()
    if value:
        return value

    try:
        return str(
            current_app.config.get("RESEND_API_KEY", "") or ""
        ).strip()
    except RuntimeError:
        return ""


def _validate_address(value, setting_name):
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
    try:
        sender = current_app.extensions.get("email_sender")
        return sender if callable(sender) else None
    except RuntimeError:
        return None


def _send_with_resend(recipient, subject, body):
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
            response_body = response.read(10000)

            if response.status not in (200, 201, 202):
                raise RuntimeError(
                    "resend_unexpected_http_status_"
                    + str(response.status)
                )

    except urllib.error.HTTPError as exc:
        try:
            error_body = exc.read(10000).decode(
                "utf-8",
                errors="replace",
            )

            try:
                error_data = json.loads(error_body)
                if isinstance(error_data, dict):
                    error_message = str(
                        error_data.get("message")
                        or error_data.get("error")
                        or error_data.get("name")
                        or "No error message supplied"
                    )
                else:
                    error_message = str(error_data)
            except (ValueError, TypeError):
                error_message = error_body or "No response details"

            error_message = error_message[:1000]

        except Exception:
            error_message = "No response details available"

        raise RuntimeError(
            "resend_http_error_"
            + str(exc.code)
            + ": "
            + error_message
        ) from None

    except urllib.error.URLError as exc:
        reason = str(getattr(exc, "reason", "connection_error"))
        raise RuntimeError(
            "resend_connection_failed: " + reason[:200]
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

    return _send_with_resend(
        recipient,
        subject,
        body,
    )
