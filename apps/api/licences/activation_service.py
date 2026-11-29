
"""Single entry point for licence activation policy."""

from .trial_service import activate_trial
from .vip_service import activate_assigned_vip


def activate_trial_for_user(user_id, now=None):
    """Activate a trial for an eligible user."""

    if not user_id:
        raise ValueError("user_id_required")

    return activate_trial(
        user_id=user_id,
        now=now,
    )


def activate_vip_for_user(user_id, code):
    """Activate an assigned VIP licence for an eligible user."""

    if not user_id:
        raise ValueError("user_id_required")

    code = str(code or "").strip().upper()

    if code not in {"BOSSMODE98", "BOSSMODE99"}:
        raise ValueError("invalid_vip_license_code")

    return activate_assigned_vip(
        user_id=user_id,
        code=code,
    )
