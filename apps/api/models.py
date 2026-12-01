
from datetime import datetime, timezone

from werkzeug.security import generate_password_hash, check_password_hash

from .extensions import db


def utcnow():
    return datetime.now(timezone.utc)


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(
        db.String(254),
        unique=True,
        nullable=False,
        index=True,
    )
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(
        db.String(20),
        nullable=False,
        default="customer",
    )
    email_verified = db.Column(
        db.Boolean,
        nullable=False,
        default=False,
    )
    session_version = db.Column(
        db.Integer,
        nullable=False,
        default=0,
    )
    created_at = db.Column(
        db.DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )

    def set_password(self, raw):
        self.password_hash = generate_password_hash(raw)

    def check_password(self, raw):
        return check_password_hash(self.password_hash, raw)


class TradingAccount(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id"),
        nullable=False,
        index=True,
    )
    label = db.Column(db.String(80), nullable=False)
    broker = db.Column(
        db.String(80),
        nullable=False,
        default="Exness",
    )
    login = db.Column(db.String(40), nullable=False)
    server = db.Column(db.String(120), nullable=False)
    mode = db.Column(
        db.String(10),
        nullable=False,
        default="demo",
    )
    symbol = db.Column(
        db.String(40),
        nullable=False,
        default="AUTO",
    )
    risk_settings = db.Column(
        db.JSON,
        nullable=False,
        default=dict,
    )
    desired_state = db.Column(
        db.String(12),
        nullable=False,
        default="STOPPED",
    )
    actual_state = db.Column(
        db.String(20),
        nullable=False,
        default="UNKNOWN",
    )
    agent_id = db.Column(
        db.String(80),
        nullable=True,
        index=True,
    )
    is_deleted = db.Column(
        db.Boolean,
        nullable=False,
        default=False,
        server_default=db.false(),
    )
    ea_token_hash = db.Column(db.String(64), nullable=True)
    ea_token_version = db.Column(
        db.Integer,
        nullable=False,
        default=1,
    )
    ea_token_ciphertext = db.Column(db.Text, nullable=True)
    last_seen = db.Column(
        db.DateTime(timezone=True),
        nullable=True,
    )
    created_at = db.Column(
        db.DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )


class Agent(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    agent_id = db.Column(
        db.String(80),
        unique=True,
        nullable=False,
    )
    hostname = db.Column(db.String(120), nullable=True)
    last_seen = db.Column(
        db.DateTime(timezone=True),
        nullable=True,
    )
    status = db.Column(
        db.String(20),
        default="OFFLINE",
    )
    secret_hash = db.Column(db.String(64), nullable=True)
    capacity = db.Column(
        db.Integer,
        nullable=False,
        default=20,
    )
    metrics = db.Column(
        db.JSON,
        nullable=False,
        default=dict,
    )


class Command(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    account_id = db.Column(
        db.Integer,
        db.ForeignKey("trading_account.id"),
        nullable=False,
        index=True,
    )
    command = db.Column(db.String(20), nullable=False)
    payload = db.Column(
        db.JSON,
        nullable=False,
        default=dict,
    )
    status = db.Column(
        db.String(20),
        nullable=False,
        default="PENDING",
        index=True,
    )
    created_at = db.Column(
        db.DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )
    claimed_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True,
    )
    completed_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True,
    )
    result = db.Column(db.JSON, nullable=True)


class AccountEvent(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    account_id = db.Column(
        db.Integer,
        db.ForeignKey("trading_account.id"),
        nullable=False,
        index=True,
    )
    event_type = db.Column(db.String(40), nullable=False)
    payload = db.Column(
        db.JSON,
        nullable=False,
        default=dict,
    )
    event_key = db.Column(
        db.String(120),
        nullable=True,
        unique=True,
        index=True,
    )
    created_at = db.Column(
        db.DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )


class Entitlement(db.Model):
    """VIP or trial licence entitlement."""

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id"),
        nullable=False,
        index=True,
    )
    code = db.Column(db.String(30), nullable=False)
    status = db.Column(
        db.String(20),
        nullable=False,
        default="ACTIVE",
    )
    expires_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True,
    )
    created_at = db.Column(
        db.DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )


class AccountCredential(db.Model):
    """Encrypted broker secret, scoped to one trading account."""

    id = db.Column(db.Integer, primary_key=True)
    account_id = db.Column(
        db.Integer,
        db.ForeignKey("trading_account.id"),
        unique=True,
        nullable=False,
        index=True,
    )
    password_ciphertext = db.Column(db.Text, nullable=False)
    version = db.Column(
        db.Integer,
        nullable=False,
        default=1,
    )
    revoked = db.Column(
        db.Boolean,
        nullable=False,
        default=False,
    )
    updated_at = db.Column(
        db.DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )


class EmailChallenge(db.Model):
    """Hashed one-time email verification and password-reset challenge."""

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id"),
        nullable=False,
        index=True,
    )
    purpose = db.Column(
        db.String(24),
        nullable=False,
        index=True,
    )
    salt = db.Column(db.String(64), nullable=False)
    code_hash = db.Column(db.String(64), nullable=False)
    expires_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
    )
    attempts = db.Column(
        db.Integer,
        nullable=False,
        default=0,
    )
    consumed_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True,
    )
    created_at = db.Column(
        db.DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )


class AuditLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    actor_user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id"),
        nullable=True,
        index=True,
    )
    action = db.Column(
        db.String(80),
        nullable=False,
        index=True,
    )
    target_type = db.Column(
        db.String(40),
        nullable=True,
    )
    target_id = db.Column(
        db.String(80),
        nullable=True,
    )
    details = db.Column(
        db.JSON,
        nullable=False,
        default=dict,
    )
    remote_addr = db.Column(
        db.String(64),
        nullable=True,
    )
    created_at = db.Column(
        db.DateTime(timezone=True),
        default=utcnow,
        nullable=False,
        index=True,
    )


class RateLimitRecord(db.Model):
    key_hash = db.Column(
        db.String(64),
        primary_key=True,
    )
    count = db.Column(
        db.Integer,
        nullable=False,
        default=0,
    )
    window_start = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        index=True,
    )
    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utcnow,
    )


class TokenBlocklist(db.Model):
    jti = db.Column(
        db.String(36),
        primary_key=True,
    )
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id"),
        nullable=False,
        index=True,
    )
    expires_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        index=True,
    )
    revoked_at = db.Column(
        db.DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )


class AccountTelemetry(db.Model):
    account_id = db.Column(
        db.Integer,
        db.ForeignKey("trading_account.id"),
        primary_key=True,
    )
    balance = db.Column(
        db.Numeric(14, 2),
        nullable=False,
        default=0,
    )
    equity = db.Column(
        db.Numeric(14, 2),
        nullable=False,
        default=0,
    )
    free_margin = db.Column(
        db.Numeric(14, 2),
        nullable=False,
        default=0,
    )
    floating_pnl = db.Column(
        db.Numeric(14, 2),
        nullable=False,
        default=0,
    )
    open_positions_count = db.Column(
        db.Integer,
        nullable=False,
        default=0,
    )
    active_symbol = db.Column(
        db.String(40),
        nullable=True,
    )
    entries_enabled = db.Column(
        db.Boolean,
        nullable=False,
        default=False,
    )
    connected_to_broker = db.Column(
        db.Boolean,
        nullable=False,
        default=False,
    )
    updated_at = db.Column(
        db.DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )
