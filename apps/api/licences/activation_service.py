"""Single entry point for licence activation policy."""

from .trial_service import activate_trial
from .vip_service import activate_assigned_vip
from .service import VIP_CODES, validate_user_id


def activate_trial_for_user(user_id, now=None):
    user_id = validate_user_id(user_id)
    return activate_trial(user_id=user_id, now=now)


def activate_vip_for_user(user_id, code):
    user_id = validate_user_id(user_id)
    code = str(code or "").strip().upper()
    if code not in VIP_CODES:
        raise ValueError("invalid_vip_license_code")
    return activate_assigned_vip(user_id=user_id, code=code)
