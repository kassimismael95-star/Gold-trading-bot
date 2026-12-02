from apps.api.app import create_app
from apps.api.config import Settings


def test_refresh_and_logout_revokes_access_and_refresh():
    app = create_app(
        Settings(
            database_url="sqlite://",
            cors_origins="",
        )
    )

    client = app.test_client()

    registered = client.post(
        "/api/auth/register",
        json={
            "email": "session@example.com",
            "password": "long-password-123",
        },
    )

    assert registered.status_code == 201

    access_token = registered.json["access_token"]
    refresh_token = registered.json["refresh_token"]

    refreshed = client.post(
        "/api/auth/refresh",
        headers={
            "Authorization": f"Bearer {refresh_token}",
        },
        json={},
    )

    assert refreshed.status_code == 200

    logout = client.post(
        "/api/auth/logout",
        headers={
            "Authorization": f"Bearer {access_token}",
        },
        json={
            "refresh_token": refresh_token,
        },
    )

    assert logout.status_code == 200

    refresh_after_logout = client.post(
        "/api/auth/refresh",
        headers={
            "Authorization": f"Bearer {refresh_token}",
        },
        json={},
    )

    assert refresh_after_logout.status_code == 401

    accounts_after_logout = client.get(
        "/api/accounts",
        headers={
            "Authorization": f"Bearer {access_token}",
        },
    )

    assert accounts_after_logout.status_code == 401
