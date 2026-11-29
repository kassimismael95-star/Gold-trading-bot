
"""Background payment maintenance.

For production, prefer a dedicated managed scheduler/cron process.
The optional background thread is best-effort and PostgreSQL-only.
"""

import threading
import time


ADVISORY_LOCK_ID = 884201761
MIN_SYNC_INTERVAL_SECONDS = 300


def run_balance_sync(app):
    """Run one balance sync inside the Flask application context."""

    with app.app_context():
        from .wallet_balance_sync import sync_all_provider_balances

        return sync_all_provider_balances()


def start_periodic_balance_sync(app, interval_seconds=3600):
    """Start one best-effort periodic sync thread per app instance.

    PostgreSQL advisory locking prevents multiple worker processes
    from performing the same scheduled operation simultaneously.

    This is not a replacement for a dedicated scheduler.
    """

    try:
        interval = max(
            MIN_SYNC_INTERVAL_SECONDS,
            int(interval_seconds),
        )
    except (TypeError, ValueError):
        raise ValueError("invalid_balance_sync_interval")

    # Protect against two threads attempting startup simultaneously.
    startup_lock = app.extensions.get(
        "balance_sync_startup_lock"
    )

    if startup_lock is None:
        startup_lock = threading.Lock()
        app.extensions["balance_sync_startup_lock"] = startup_lock

    with startup_lock:
        if app.extensions.get("balance_sync_thread_started"):
            return False

        def loop():
            from sqlalchemy import text

            while True:
                try:
                    with app.app_context():
                        from ..extensions import db

                        engine = db.engine

                        if engine.dialect.name != "postgresql":
                            app.logger.warning(
                                "Periodic balance sync requires PostgreSQL "
                                "advisory locks; use a dedicated scheduler "
                                "or PostgreSQL for this background thread."
                            )
                        else:
                            with engine.connect() as connection:
                                acquired = False

                                try:
                                    acquired = bool(
                                        connection.execute(
                                            text(
                                                "SELECT pg_try_advisory_lock(:lock_id)"
                                            ),
                                            {
                                                "lock_id": ADVISORY_LOCK_ID
                                            },
                                        ).scalar()
                                    )

                                    if acquired:
                                        try:
                                            from .wallet_balance_sync import (
                                                sync_all_provider_balances,
                                            )

                                            sync_all_provider_balances()

                                        except Exception:
                                            db.session.rollback()
                                            app.logger.exception(
                                                "Merchant balance sync failed"
                                            )

                                        try:
                                            cleanup_operational_tables()

                                        except Exception:
                                            db.session.rollback()
                                            app.logger.exception(
                                                "Operational cleanup failed"
                                            )

                                finally:
                                    if acquired:
                                        try:
                                            connection.execute(
                                                text(
                                                    "SELECT pg_advisory_unlock(:lock_id)"
                                                ),
                                                {
                                                    "lock_id": ADVISORY_LOCK_ID
                                                },
                                            )
                                            connection.commit()

                                        except Exception:
                                            app.logger.exception(
                                                "Failed to release PostgreSQL "
                                                "balance sync advisory lock"
                                            )
                                            connection.invalidate()

                except Exception:
                    app.logger.exception(
                        "Periodic merchant balance sync failed"
                    )

                time.sleep(interval)

        thread = threading.Thread(
            target=loop,
            name="gold-balance-sync",
            daemon=True,
        )

        try:
            thread.start()
        except Exception:
            app.logger.exception(
                "Could not start merchant balance sync thread"
            )
            raise

        app.extensions["balance_sync_thread_started"] = True
        return True


def cleanup_operational_tables():
    """Remove expired security records and expire due subscriptions."""

    from datetime import datetime, timezone, timedelta

    from ..extensions import db
    from ..models import (
        RateLimitRecord,
        TokenBlocklist,
        EmailChallenge,
    )

    now = datetime.now(timezone.utc)

    try:
        RateLimitRecord.query.filter(
            RateLimitRecord.window_start
            < now - timedelta(days=7)
        ).delete(synchronize_session=False)

        TokenBlocklist.query.filter(
            TokenBlocklist.expires_at < now
        ).delete(synchronize_session=False)

        EmailChallenge.query.filter(
            EmailChallenge.created_at
            < now - timedelta(days=30)
        ).delete(synchronize_session=False)

        from ..subscriptions.expiry_service import expire_due

        expire_due(now)

        db.session.commit()

    except Exception:
        db.session.rollback()
        raise
