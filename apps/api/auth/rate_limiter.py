
"""Database-backed rate limiting for multi-worker deployments.

Features:
- Shared PostgreSQL rate limits across application workers.
- HMAC-protected limiter keys; raw IPs and emails are never stored.
- Atomic row updates using database transactions and row locking.
- Fail-closed behaviour in production if the database is unavailable.
- Thread-safe local fallback for tests and development without an app context.
"""

import hmac
import math

from collections import defaultdict, deque
from datetime import datetime, timezone, timedelta
from hashlib import sha256
from threading import Lock
from time import monotonic

from flask import current_app, has_app_context
from sqlalchemy.exc import IntegrityError


class RateLimiter:
    def __init__(self, limit=8, window=60):
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or limit < 1
        ):
            raise ValueError(
                "rate_limit_must_be_positive_integer"
            )

        if (
            isinstance(window, bool)
            or not isinstance(window, (int, float))
            or not math.isfinite(float(window))
            or window <= 0
        ):
            raise ValueError(
                "rate_window_must_be_positive_number"
            )

        self.limit = limit
        self.window = float(window)

        self.events = defaultdict(deque)
        self._lock = Lock()

    def allow(self, key):
        """Return True only when the request is within its rate limit."""

        if key is None:
            return False

        key = str(key).strip()

        if not key or len(key) > 1024:
            return False

        if has_app_context():
            try:
                return self._allow_database(key)

            except Exception:
                try:
                    from ..extensions import db
                    db.session.rollback()
                except Exception:
                    pass

                if current_app.config.get("APP_ENV") == "production":
                    current_app.logger.exception(
                        "Database rate limiter unavailable; request denied"
                    )
                    return False

                current_app.logger.warning(
                    "Database rate limiter unavailable; "
                    "using development fallback"
                )

        return self._allow_local(key)

    def _allow_local(self, key):
        """Thread-safe fallback for development and isolated tests."""

        now = monotonic()

        with self._lock:
            events = self.events[key]

            while (
                events
                and now - events[0] >= self.window
            ):
                events.popleft()

            if len(events) >= self.limit:
                return False

            events.append(now)

            # Prevent unlimited local memory growth.
            if len(self.events) > 10000:
                inactive = [
                    stored_key
                    for stored_key, queue in self.events.items()
                    if (
                        not queue
                        or now - queue[-1] >= self.window
                    )
                ]

                for stored_key in inactive:
                    self.events.pop(stored_key, None)

            return True

    def _key_digest(self, key):
        """Create a keyed digest so stored keys cannot be easily guessed."""

        secret = current_app.config.get("SECRET_KEY")

        if not secret:
            raise RuntimeError(
                "rate_limiter_secret_unavailable"
            )

        pepper = str(secret).encode("utf-8")

        return hmac.new(
            pepper,
            key.encode("utf-8"),
            sha256,
        ).hexdigest()

    @staticmethod
    def _utc(value):
        """Normalize database timestamps to timezone-aware UTC."""

        if value is None:
            raise ValueError(
                "rate_limit_timestamp_missing"
            )

        if value.tzinfo is None:
            return value.replace(
                tzinfo=timezone.utc
            )

        return value.astimezone(timezone.utc)

    def _allow_database(self, key):
        """Enforce a shared fixed-window limit using the database."""

        from ..extensions import db
        from ..models import RateLimitRecord

        digest = self._key_digest(key)
        now = datetime.now(timezone.utc)

        # Retry once if simultaneous workers create the same new row.
        for attempt in range(2):

            row = (
                RateLimitRecord.query
                .filter_by(key_hash=digest)
                .with_for_update()
                .first()
            )

            if row is None:
                row = RateLimitRecord(
                    key_hash=digest,
                    count=1,
                    window_start=now,
                    updated_at=now,
                )

                db.session.add(row)

                try:
                    db.session.commit()
                    return True

                except IntegrityError:
                    db.session.rollback()

                    if attempt == 0:
                        continue

                    return False

            window_start = self._utc(
                row.window_start
            )

            elapsed = now - window_start

            if elapsed >= timedelta(seconds=self.window):
                row.count = 1
                row.window_start = now
                row.updated_at = now

                db.session.commit()
                return True

            if row.count < 0:
                raise RuntimeError(
                    "invalid_rate_limit_counter"
                )

            if row.count >= self.limit:
                db.session.rollback()
                return False

            row.count += 1
            row.updated_at = now

            db.session.commit()
            return True

        return False
