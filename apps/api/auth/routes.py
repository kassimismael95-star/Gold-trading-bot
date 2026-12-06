
"""
Authentication routes for Gold Scalper AI.

Supports:
- Registration and email verification
- Login and JWT refresh
- Email-based password reset
- Local authenticated password change
- Access and refresh token revocation
- Database-backed rate limiting

Licence activation is handled separately by the licence service.
"""

from datetime import datetime, timezone, timedelta
import secrets

from flask import Blueprint, request, jsonify, current_app
from flask_jwt_extended import (
    jwt_required,
    get_jwt,
    get_jwt_identity,
    decode_token,
)

from ..extensions import db
from ..models import User, EmailChallenge, TokenBlocklist

from .otp_service import (
    generate_otp,
    hash_otp,
    verify_otp,
)
from .email_service import send_email
from .rate_limiter import RateLimiter
from .session_service import create_user_tokens


bp = Blueprint("auth", __name__, url_prefix="/api/auth")

_limiter = RateLimiter(limit=8, window=300)

OTP_TTL = timedelta(minutes=10)
RESET_TTL = timedelta(minutes=30)
RESEND_COOLDOWN = timedelta(seconds=60)

MAX_ATTEMPTS = 5
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 512
MAX_EMAIL_LENGTH = 254


def _now():
    return datetime.now(timezone.utc)


def _json():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _email(value):
    if not isinstance(value, str):
        return ""

    value = value.strip().lower()

    if (
        not value
        or len(value) > MAX_EMAIL_LENGTH
        or "@" not in value
        or value.startswith("@")
        or value.endswith("@")
        or any(character.isspace() for character in value)
    ):
        return ""

    local, separator, domain = value.rpartition("@")

    if (
        not separator
        or not local
        or not domain
        or "." not in domain
        or domain.startswith(".")
        or domain.endswith(".")
    ):
        return ""

    return value


def _client_ip():
    return request.remote_addr or "unknown"


def _rate_key(action, email=None):
    parts = [action, _client_ip()]

    if email:
        parts.append(email)

    return ":".join(parts)


def _password_valid(password):
    return (
        isinstance(password, str)
        and MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH
    )


def _utc(value):
    if value is None:
        return None

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def _issue(user, purpose):
    """Invalidate outstanding challenges and issue a new challenge."""

    if purpose not in ("VERIFY", "RESET"):
        raise ValueError("invalid_challenge_purpose")

    now = _now()

    (
        EmailChallenge.query
        .filter_by(
            user_id=user.id,
            purpose=purpose,
            consumed_at=None,
        )
        .update(
            {"consumed_at": now},
            synchronize_session=False,
        )
    )

    code = generate_otp()
    salt = secrets.token_hex(32)

    challenge = EmailChallenge(
        user_id=user.id,
        purpose=purpose,
        salt=salt,
        code_hash=hash_otp(code, salt),
        expires_at=(
            now + OTP_TTL
            if purpose == "VERIFY"
            else now + RESET_TTL
        ),
    )

    db.session.add(challenge)
    db.session.commit()

    return code


def _send(user, purpose, code):
    if purpose == "VERIFY":
        subject = "Verify your Gold Scalper AI account"

        body = (
            f"Your Gold Scalper AI verification code is {code}.\n\n"
            "This code expires in 10 minutes.\n"
            "If you did not create this account, ignore this email."
        )

    elif purpose == "RESET":
        subject = "Gold Scalper AI password reset"

        body = (
            f"Your password reset code is {code}.\n\n"
            "This code expires in 30 minutes.\n"
            "If you did not request a password reset, ignore this email."
        )

    else:
        raise ValueError("invalid_email_purpose")

    send_email(user.email, subject, body)


def _valid_challenge(row, now=None):
    if row is None or row.consumed_at is not None:
        return False

    now = now or _now()
    expires = _utc(row.expires_at)

    if expires is None or now >= expires:
        return False

    attempts = row.attempts or 0

    return attempts < MAX_ATTEMPTS


def _latest_challenge(user, purpose):
    return (
        EmailChallenge.query
        .filter_by(
            user_id=user.id,
            purpose=purpose,
            consumed_at=None,
        )
        .order_by(EmailChallenge.id.desc())
        .first()
    )


def _token_response(user, status=200):
    tokens = create_user_tokens(user)

    return jsonify(
        **tokens,
        user={
            "id": user.id,
            "email": user.email,
        },
    ), status


def _block_token(claims, user_id):
    """Persist token revocation until token expiry."""

    jti = claims.get("jti")
    expiry = claims.get("exp")

    if not jti or not expiry:
        return

    db.session.merge(
        TokenBlocklist(
            jti=jti,
            user_id=user_id,
            expires_at=datetime.fromtimestamp(
                int(expiry),
                timezone.utc,
            ),
        )
    )


def _authenticated_user():
    """Resolve the current user from the verified JWT identity."""

    identity = get_jwt_identity()

    try:
        user_id = int(identity)
    except (TypeError, ValueError, OverflowError):
        return None

    if user_id <= 0:
        return None

    return db.session.get(User, user_id)


# ============================================================
# REGISTRATION
# ============================================================

@bp.post("/register")
def register():
    data = _json()

    email = _email(data.get("email"))
    password = data.get("password")

    if not _limiter.allow(_rate_key("register")):
        return jsonify(error="rate_limited"), 429

    if not email or not _password_valid(password):
        return jsonify(
            error="valid_email_and_password_min_8_chars_required"
        ), 400

    if User.query.filter_by(email=email).first():
        return jsonify(error="email_already_registered"), 409

    user = User(email=email)
    user.set_password(password)
    user.email_verified = False

    try:
        db.session.add(user)
        db.session.commit()

    except Exception:
        db.session.rollback()
        current_app.logger.exception("Account registration failed")
        return jsonify(error="registration_failed"), 500

    smtp_configured = bool(
        current_app.config.get("SMTP_HOST")
        and current_app.config.get("EMAIL_FROM")
    )

    if (
        current_app.config.get("APP_ENV") != "production"
        and not smtp_configured
    ):
        user.email_verified = True

        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            current_app.logger.exception(
                "Development email verification shortcut failed"
            )
            return jsonify(error="registration_failed"), 500

        return _token_response(user, 201)

    try:
        code = _issue(user, "VERIFY")
        _send(user, "VERIFY", code)

    except Exception:
        db.session.rollback()
        current_app.logger.exception(
            "Verification email delivery failed for user_id=%s",
            user.id,
        )
        return jsonify(
            error="verification_email_delivery_failed"
        ), 503

    return jsonify(message="verification_code_sent"), 201


# ============================================================
# EMAIL VERIFICATION
# ============================================================

@bp.post("/verify-email")
def verify_email():
    data = _json()

    email = _email(data.get("email"))
    code = str(data.get("code", "")).strip()

    if not email:
        return jsonify(error="invalid_or_expired_code"), 400

    if not _limiter.allow(_rate_key("verify", email)):
        return jsonify(error="rate_limited"), 429

    user = User.query.filter_by(email=email).first()

    if not user:
        return jsonify(error="invalid_or_expired_code"), 400

    if user.email_verified:
        return jsonify(error="email_already_verified"), 409

    row = _latest_challenge(user, "VERIFY")
    now = _now()

    if not _valid_challenge(row, now):
        return jsonify(error="invalid_or_expired_code"), 400

    row.attempts = (row.attempts or 0) + 1

    if not verify_otp(code, row.salt, row.code_hash):
        db.session.commit()
        return jsonify(error="invalid_or_expired_code"), 400

    row.consumed_at = now
    user.email_verified = True

    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception(
            "Email verification database update failed"
        )
        return jsonify(error="verification_failed"), 500

    return _token_response(user)


# ============================================================
# RESEND VERIFICATION
# ============================================================

@bp.post("/verification/resend")
def resend_verification():
    data = _json()
    email = _email(data.get("email"))

    if not email:
        return jsonify(
            message="if_account_requires_verification_code_was_sent"
        ), 200

    if not _limiter.allow(_rate_key("resend", email)):
        return jsonify(error="rate_limited"), 429

    user = User.query.filter_by(email=email).first()

    if not user or user.email_verified:
        return jsonify(
            message="if_account_requires_verification_code_was_sent"
        ), 200

    recent = (
        EmailChallenge.query
        .filter_by(user_id=user.id, purpose="VERIFY")
        .order_by(EmailChallenge.id.desc())
        .first()
    )

    if recent and recent.created_at:
        created = _utc(recent.created_at)

        if _now() - created < RESEND_COOLDOWN:
            return jsonify(error="resend_cooldown"), 429

    try:
        code = _issue(user, "VERIFY")
        _send(user, "VERIFY", code)

    except Exception:
        db.session.rollback()
        current_app.logger.exception(
            "Verification resend failed for user_id=%s",
            user.id,
        )
        return jsonify(
            error="verification_email_delivery_failed"
        ), 503

    return jsonify(message="verification_code_sent"), 200


# ============================================================
# LOGIN
# ============================================================

@bp.post("/login")
def login():
    data = _json()

    email = _email(data.get("email"))
    password = data.get("password")

    if not _limiter.allow(_rate_key("login", email)):
        return jsonify(error="rate_limited"), 429

    if not email or not isinstance(password, str):
        return jsonify(error="invalid_credentials"), 401

    if len(password) > MAX_PASSWORD_LENGTH:
        return jsonify(error="invalid_credentials"), 401

    user = User.query.filter_by(email=email).first()

    if not user or not user.check_password(password):
        return jsonify(error="invalid_credentials"), 401

    if not user.email_verified and user.role != "admin":
        return jsonify(error="email_verification_required"), 403

    return _token_response(user)


# ============================================================
# LOCAL PASSWORD CHANGE
# ============================================================

@bp.post("/password/change")
@jwt_required()
def change_password():
    """
    Change password using the currently authenticated session.

    No email reset code is required.
    The JWT identifies the account; a submitted email is never trusted.
    """

    claims = get_jwt()
    data = _json()

    user = _authenticated_user()

    if user is None:
        return jsonify(error="user_not_found"), 404

    current_password = data.get("current_password")
    new_password = data.get("new_password")

    if (
        not isinstance(current_password, str)
        or not isinstance(new_password, str)
    ):
        return jsonify(
            error="current_and_new_password_required"
        ), 400

    if len(current_password) > MAX_PASSWORD_LENGTH:
        return jsonify(error="invalid_current_password"), 400

    if not _password_valid(new_password):
        return jsonify(
            error="new_password_must_be_at_least_8_characters"
        ), 400

    if not user.check_password(current_password):
        return jsonify(error="incorrect_current_password"), 401

    if current_password == new_password:
        return jsonify(
            error="new_password_must_be_different"
        ), 400

    try:
        user.set_password(new_password)

        # Invalidate existing access and refresh tokens.
        user.session_version = int(user.session_version or 0) + 1

        # Also explicitly revoke the token used for this request.
        _block_token(claims, user.id)

        db.session.commit()

    except Exception:
        db.session.rollback()

        current_app.logger.exception(
            "Local password change failed for user_id=%s",
            user.id,
        )

        return jsonify(error="password_change_failed"), 500

    return jsonify(
        ok=True,
        message="password_changed_successfully",
        requires_login=True,
    ), 200


# ============================================================
# PASSWORD RESET REQUEST
# ============================================================

@bp.post("/password-reset/request")
def password_reset_request():
    data = _json()
    email = _email(data.get("email"))

    if not _limiter.allow(
        _rate_key("reset-request", email or "invalid")
    ):
        return jsonify(error="rate_limited"), 429

    user = (
        User.query.filter_by(email=email).first()
        if email
        else None
    )

    if user:
        try:
            code = _issue(user, "RESET")
            _send(user, "RESET", code)

        except Exception:
            db.session.rollback()
            current_app.logger.exception(
                "Password reset email delivery failed for user_id=%s",
                user.id,
            )

    return jsonify(
        message="if_account_exists_reset_code_was_sent"
    ), 200


# ============================================================
# PASSWORD RESET CONFIRMATION
# ============================================================

@bp.post("/password-reset/confirm")
def password_reset_confirm():
    data = _json()

    email = _email(data.get("email"))
    code = str(data.get("code", "")).strip()
    password = data.get("new_password")

    if not _limiter.allow(
        _rate_key("reset-confirm", email or "invalid")
    ):
        return jsonify(error="rate_limited"), 429

    if not email or not _password_valid(password):
        return jsonify(
            error="valid_email_and_password_min_8_chars_required"
        ), 400

    if len(code) != 4 or not code.isdigit():
        return jsonify(error="invalid_or_expired_code"), 400

    user = User.query.filter_by(email=email).first()

    if not user:
        return jsonify(error="invalid_or_expired_code"), 400

    row = _latest_challenge(user, "RESET")
    now = _now()

    if not _valid_challenge(row, now):
        return jsonify(error="invalid_or_expired_code"), 400

    row.attempts = (row.attempts or 0) + 1

    if not verify_otp(code, row.salt, row.code_hash):
        db.session.commit()
        return jsonify(error="invalid_or_expired_code"), 400

    row.consumed_at = now
    user.set_password(password)
    user.session_version = int(user.session_version or 0) + 1

    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception(
            "Password reset database update failed"
        )
        return jsonify(error="password_reset_failed"), 500

    return jsonify(message="password_reset_successful"), 200


# ============================================================
# REFRESH ACCESS TOKEN
# ============================================================

@bp.post("/refresh")
@jwt_required(refresh=True)
def refresh_access_token():
    identity = get_jwt_identity()

    try:
        user_id = int(identity)
    except (TypeError, ValueError, OverflowError):
        return jsonify(error="invalid_token_identity"), 401

    user = db.session.get(User, user_id)

    if not user:
        return jsonify(error="user_not_found"), 401

    if not user.email_verified and user.role != "admin":
        return jsonify(error="email_verification_required"), 403

    from flask_jwt_extended import create_access_token

    access_token = create_access_token(
        identity=str(user.id),
        additional_claims={
            "session_version": int(user.session_version or 0)
        },
    )

    return jsonify(access_token=access_token), 200


# ============================================================
# LOGOUT ACCESS TOKEN
# ============================================================

@bp.post("/logout")
@jwt_required()
def logout():
    claims = get_jwt()

    try:
        user_id = int(get_jwt_identity())
    except (TypeError, ValueError, OverflowError):
        return jsonify(error="invalid_token_identity"), 401

    try:
        _block_token(claims, user_id)

        data = _json()
        refresh_token = data.get("refresh_token", "")

        if refresh_token:
            try:
                refresh_claims = decode_token(str(refresh_token))

                if (
                    refresh_claims.get("sub") == str(user_id)
                    and refresh_claims.get("type") == "refresh"
                ):
                    _block_token(refresh_claims, user_id)

            except Exception:
                pass

        db.session.commit()

    except Exception:
        db.session.rollback()
        current_app.logger.exception(
            "Logout token revocation failed for user_id=%s",
            user_id,
        )
        return jsonify(error="logout_failed"), 500

    return jsonify(ok=True), 200


# ============================================================
# LOGOUT REFRESH TOKEN
# ============================================================

@bp.post("/logout-refresh")
@jwt_required(refresh=True)
def logout_refresh():
    claims = get_jwt()

    try:
        user_id = int(get_jwt_identity())
    except (TypeError, ValueError, OverflowError):
        return jsonify(error="invalid_token_identity"), 401

    try:
        _block_token(claims, user_id)
        db.session.commit()

    except Exception:
        db.session.rollback()
        current_app.logger.exception(
            "Refresh token revocation failed for user_id=%s",
            user_id,
        )
        return jsonify(error="logout_failed"), 500

    return jsonify(ok=True), 200
