
"""Application configuration and production settings validation."""

import base64
import binascii
import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


def _env_bool(name, default=False):
    """Read a boolean environment variable safely."""

    value = os.getenv(name)

    if value is None:
        return default

    return value.strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _env_int(name, default):
    """Read an integer environment variable safely."""

    value = os.getenv(name, str(default)).strip()

    try:
        return int(value)
    except (TypeError, ValueError):
        raise RuntimeError(
            f"{name}_must_be_an_integer"
        )


@dataclass(frozen=True)
class Settings:
    app_env: str = os.getenv(
        "APP_ENV",
        "development",
    ).strip().lower()

    secret_key: str = os.getenv(
        "APP_SECRET_KEY",
        "dev-only-change-me",
    )

    jwt_secret_key: str = os.getenv(
        "JWT_SECRET_KEY",
        "dev-jwt-change-me",
    )

    database_url: str = os.getenv(
        "DATABASE_URL",
        "sqlite:///gold_scalper_dev.db",
    )

    cors_origins: str = os.getenv(
        "CORS_ORIGINS",
        "http://localhost:5000",
    )

    agent_shared_secret: str = os.getenv(
        "AGENT_SHARED_SECRET",
        "",
    )

    bootstrap_admin_email: str = os.getenv(
        "BOOTSTRAP_ADMIN_EMAIL",
        "",
    )

    bootstrap_admin_password: str = os.getenv(
        "BOOTSTRAP_ADMIN_PASSWORD",
        "",
    )

    smtp_port: int = _env_int(
        "SMTP_PORT",
        587,
    )

    allow_live_trading: bool = _env_bool(
        "ALLOW_LIVE_TRADING",
        False,
    )


def validate_production_settings(settings):
    """
    Validate all mandatory production configuration.

    Production startup fails closed when secrets, database,
    encryption, email, or origin configuration is invalid.
    """

    required = {
        "APP_SECRET_KEY": settings.secret_key,
        "JWT_SECRET_KEY": settings.jwt_secret_key,
        "AGENT_SHARED_SECRET": settings.agent_shared_secret,
        "CREDENTIAL_ENCRYPTION_KEY": os.getenv(
            "CREDENTIAL_ENCRYPTION_KEY",
            "",
        ),
        "SMTP_HOST": os.getenv(
            "SMTP_HOST",
            "",
        ),
        "EMAIL_FROM": os.getenv(
            "EMAIL_FROM",
            "",
        ),
        "CORS_ORIGINS": settings.cors_origins,
        "BOOTSTRAP_ADMIN_EMAIL": settings.bootstrap_admin_email,
        "BOOTSTRAP_ADMIN_PASSWORD": settings.bootstrap_admin_password,
    }

    missing = [
        name
        for name, value in required.items()
        if not str(value or "").strip()
    ]

    if missing:
        raise RuntimeError(
            "production_configuration_missing:"
            + ",".join(missing)
        )

    # --------------------------------------------------------
    # APPLICATION AND AGENT SECRETS
    # --------------------------------------------------------

    for name in (
        "APP_SECRET_KEY",
        "JWT_SECRET_KEY",
        "AGENT_SHARED_SECRET",
    ):
        value = str(required[name]).strip()

        if len(value) < 32:
            raise RuntimeError(
                name
                + "_must_be_at_least_32_characters"
            )

        if value in {
            "dev-only-change-me",
            "dev-jwt-change-me",
        }:
            raise RuntimeError(
                name + "_must_not_use_development_secret"
            )

    if len({
        str(settings.secret_key),
        str(settings.jwt_secret_key),
        str(settings.agent_shared_secret),
    }) != 3:
        raise RuntimeError(
            "production_secrets_must_be_different"
        )

    # --------------------------------------------------------
    # CORS
    # --------------------------------------------------------

    origins = [
        origin.strip().rstrip("/")
        for origin in str(
            settings.cors_origins
        ).split(",")
        if origin.strip()
    ]

    if not origins or "*" in origins:
        raise RuntimeError(
            "CORS_ORIGINS_must_be_explicit_in_production"
        )

    for origin in origins:
        if not origin.startswith("https://"):
            raise RuntimeError(
                "production_CORS_origins_must_use_HTTPS"
            )

        if any(char.isspace() for char in origin):
            raise RuntimeError(
                "invalid_CORS_ORIGINS"
            )

    # --------------------------------------------------------
    # SMTP
    # --------------------------------------------------------

    if not 1 <= settings.smtp_port <= 65535:
        raise RuntimeError(
            "SMTP_PORT_out_of_range"
        )

    smtp_host = str(
        os.getenv("SMTP_HOST", "")
    ).strip()

    if any(char.isspace() for char in smtp_host):
        raise RuntimeError(
            "invalid_SMTP_HOST"
        )

    email_from = str(
        required["EMAIL_FROM"]
    ).strip()

    if (
        "@" not in email_from
        or email_from.startswith("@")
        or email_from.endswith("@")
        or any(char.isspace() for char in email_from)
    ):
        raise RuntimeError(
            "EMAIL_FROM_must_be_a_valid_email_address"
        )

    # --------------------------------------------------------
    # BOOTSTRAP ADMINISTRATOR
    # --------------------------------------------------------

    admin_email = str(
        settings.bootstrap_admin_email
    ).strip()

    if (
        "@" not in admin_email
        or admin_email.startswith("@")
        or admin_email.endswith("@")
        or any(char.isspace() for char in admin_email)
    ):
        raise RuntimeError(
            "BOOTSTRAP_ADMIN_EMAIL_must_be_valid"
        )

    if len(
        str(settings.bootstrap_admin_password)
    ) < 12:
        raise RuntimeError(
            "BOOTSTRAP_ADMIN_PASSWORD_must_be_at_least_12_characters"
        )

    # --------------------------------------------------------
    # DATABASE
    # --------------------------------------------------------

    database_url = str(
        settings.database_url or ""
    ).strip()

    if not database_url.startswith((
        "postgresql://",
        "postgres://",
        "postgresql+psycopg://",
    )):
        raise RuntimeError(
            "production_requires_persistent_postgresql"
        )

    # --------------------------------------------------------
    # CREDENTIAL ENCRYPTION KEY
    # --------------------------------------------------------

    raw_key = str(
        required["CREDENTIAL_ENCRYPTION_KEY"]
    ).strip()

    try:
        padded_key = raw_key + "=" * (
            (4 - len(raw_key) % 4) % 4
        )

        key = base64.b64decode(
            padded_key.encode("ascii"),
            altchars=b"-_",
            validate=True,
        )

    except (
        ValueError,
        UnicodeEncodeError,
        binascii.Error,
    ) as exc:
        raise RuntimeError(
            "invalid_CREDENTIAL_ENCRYPTION_KEY"
        ) from exc

    if len(key) != 32:
        raise RuntimeError(
            "CREDENTIAL_ENCRYPTION_KEY_must_decode_to_32_bytes"
        )

    return True
