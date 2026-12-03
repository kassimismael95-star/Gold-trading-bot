
"""Gold Scalper AI — account ownership and role authorization."""


def owns_account(user, account):
    """Check whether the account belongs to the authenticated user."""

    return bool(
        user is not None
        and account is not None
        and user.id is not None
        and account.owner_id == user.id
    )


def is_admin(user):
    """Check whether the user has administrator privileges."""

    return bool(
        user is not None
        and str(getattr(user, "role", "")).strip().lower()
        == "admin"
    )


def require_owner_or_admin(user, account):
    """Allow access only to the account owner or an administrator."""

    if user is None or account is None:
        return False

    return owns_account(user, account) or is_admin(user)
