
"""Expiry job callable from the managed maintenance loop."""

import logging

from .entitlement_service import expire_due_entitlements


logger = logging.getLogger(__name__)


def run_expiry(app):
    """Run the entitlement expiry job inside the Flask app context."""

    with app.app_context():
        try:
            expired_count = expire_due_entitlements()

            logger.info(
                "Licence expiry job completed; expired=%s",
                expired_count,
            )

            return expired_count

        except Exception:
            logger.exception(
                "Licence expiry job failed"
            )
            raise
