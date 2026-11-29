
"""Single entry point for licence activation policy."""

from .trial_service import activate_trial
from .vip_service import activate_assigned_vip


VIP_CODES = {"BOSSMODE98", "BOSSMODE99"}


def _validate_user_id(user_id):
    if isinstance(user_id, bool):
        raise ValueError("user_id_required")

    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        raise ValueError("user_id_required")

    if user_id <= 0 or user_id > 2147483647:
        raise ValueError("user_id_required")

    return user_id


def activate_trial_for_user(user_id, now=None):
    """Activate a trial for an eligible customer."""

    user_id = _validate_user_id(user_id)

    return activate_trial(
        user_id=user_id,
        now=now,
    )


def activate_vip_for_user(user_id, code):
    """Activate a VIP licence previously assigned by an administrator."""

    user_id = _validate_user_id(user_id)

    code = str(code or "").strip().upper()

    if code not in VIP_CODES:
        raise ValueError("invalid_vip_license_code")

    return activate_assigned_vip(
        user_id=user_id,
        code=code,
    )
