
"""Shared ownership and role authorization policies."""


def owns_account(user, account):
    """Return True only when the account belongs to the authenticated user."""
    if user is None or account is None:
        return False

    user_id = getattr(user, "id", None)
    owner_id = getattr(account, "owner_id", None)

    return user_id is not None and owner_id is not None and user_id == owner_id


def is_admin(user):
    """Check the explicitly assigned administrator role."""
    return bool(
        user is not None
        and str(getattr(user, "role", "")).strip().lower() == "admin"
    )


def require_owner_or_admin(user, account):
    """Allow access only to the account owner or an administrator."""
    return is_admin(user) or owns_account(user, account)
