
"""Database-backed rate limiting for multi-worker deployments.

Raw email addresses, IP addresses and limiter keys are never persisted.
Production requests fail closed if the database limiter is unavailable.
"""

from collections import defaultdict, deque
from datetime import datetime, timezone, timedelta
from hashlib import sha256
from threading import Lock
from time import monotonic

from flask import current_app, has_app_context
from sqlalchemy.exc import IntegrityError


class RateLimiter:
    def __init__(self, limit=8, window=60):
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("rate_limit_must_be_positive_integer")

        if isinstance(window, bool) or not isinstance(window, (int, float)):
            raise ValueError("rate_window_must_be_positive_number")

        if window <= 0:
            raise ValueError("rate_window_must_be_positive_number")

        self.limit = limit
        self.window = float(window)
        self.events = defaultdict(deque)
        self._lock = Lock()

    def allow(self, key):
        """Return True when the request is within its configured limit."""
        if key is None:
            return False

        key = str(key).strip()

        if not key or len(key) > 1024:
            return False

        if has_app_context():
            try:
                return self._allow_database(key)
            except Exception:
                from flask import current_app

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

        return self._allow_local(key)

    def _allow_local(self, key):
        """Thread-safe fallback for tests and non-production use."""
        now = monotonic()

        with self._lock:
            events = self.events[key]

            while events and now - events[0] >= self.window:
                events.popleft()

            if len(events) >= self.limit:
                return False

            events.append(now)

            # Bound memory use by removing inactive keys.
            if len(self.events) > 10000:
                inactive = [
                    stored_key
                    for stored_key, queue in self.events.items()
                    if not queue or now - queue[-1] >= self.window
                ]

                for stored_key in inactive:
                    self.events.pop(stored_key, None)

            return True

    def _allow_database(self, key):
        """Use the shared database record across application workers."""
        from ..extensions import db
        from ..models import RateLimitRecord

        digest = sha256(key.encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc)

        for _ in range(2):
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
                    continue

            window_start = row.window_start

            if window_start.tzinfo is None:
                window_start = window_start.replace(tzinfo=timezone.utc)
            else:
                window_start = window_start.astimezone(timezone.utc)

            elapsed = now - window_start

            if elapsed >= timedelta(seconds=self.window):
                row.count = 1
                row.window_start = now
                row.updated_at = now
                db.session.commit()
                return True

            if row.count >= self.limit:
                db.session.rollback()
                return False

            row.count += 1
            row.updated_at = now
            db.session.commit()
            return True

        return False
