
"""Single entry point for direct licence activation policy.

Supported activation:
- BOSSMODE98 and BOSSMODE99: assigned VIP activation.
- BOSSMODE01D: controlled trial activation.

Trial duration, cooldown and activation limits are enforced by
trial_service.py. VIP assignment rules are enforced by vip_service.py.

No payment or paid-subscription activation is supported here.
"""

from .trial_service import activate_trial
from .vip_service import activate_assigned_vip

from .service import (
    VIP_CODES,
    validate_user_id,
)


def activate_trial_for_user(user_id, now=None):
    """Activate a trial after validating the user identifier."""

    validated_user_id = validate_user_id(user_id)

    return activate_trial(
        user_id=validated_user_id,
        now=now,
    )


def activate_vip_for_user(user_id, code):
    """Activate a VIP code assigned to the specified user."""

    validated_user_id = validate_user_id(user_id)

    if not isinstance(code, str):
        raise ValueError("invalid_vip_license_code")

    normalized_code = code.strip().upper()

    if normalized_code not in VIP_CODES:
        raise ValueError("invalid_vip_license_code")

    return activate_assigned_vip(
        user_id=validated_user_id,
        code=normalized_code,
    )
