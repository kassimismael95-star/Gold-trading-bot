
"""
Central database model exports.

All ORM models are defined in apps.api.models.
This module re-exports them for legacy imports such as:

    from database.models import User, TradingAccount, Payment
"""

from apps.api.models import (
    # Users and accounts
    User,
    TradingAccount,
    AccountCredential,
    AccountTelemetry,

    # Execution workers and commands
    Agent,
    ExecutionWorker,
    Command,
    AccountEvent,

    # Licensing and subscriptions
    Entitlement,
    Subscription,

    # Authentication and security
    EmailChallenge,
    AuditLog,
    RateLimitRecord,
    TokenBlocklist,

    # Payments
    Payment,
    PaymentWebhookEvent,
    PaymentRefund,
    PaymentDispute,

    # Wallet accounting
    Wallet,
    WalletTransaction,
    WalletBalanceSnapshot,
    WalletReconciliation,
)

__all__ = [
    "User",
    "TradingAccount",
    "AccountCredential",
    "AccountTelemetry",
    "Agent",
    "ExecutionWorker",
    "Command",
    "AccountEvent",
    "Entitlement",
    "Subscription",
    "EmailChallenge",
    "AuditLog",
    "RateLimitRecord",
    "TokenBlocklist",
    "Payment",
    "PaymentWebhookEvent",
    "PaymentRefund",
    "PaymentDispute",
    "Wallet",
    "WalletTransaction",
    "WalletBalanceSnapshot",
    "WalletReconciliation",
]
