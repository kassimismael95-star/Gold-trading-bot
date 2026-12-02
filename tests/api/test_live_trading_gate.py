from apps.api.app import create_app
from apps.api.config import Settings


def test_live_account_creation_is_operator_gated():
    payload = {
        "label": "live",
        "login": "123",
        "server": "Broker-Live",
        "mt5_password": "test-password",
        "mode": "live",
    }

    # Live trading disabled: account creation must be rejected.
    app_off = create_app(
        Settings(
            database_url="sqlite://",
            cors_origins="",
            allow_live_trading=False,
        )
    )

    client_off = app_off.test_client()

    registered_off = client_off.post(
        "/api/auth/register",
        json={
            "email": "live-off@example.com",
            "password": "long-password-123",
        },
    )

    assert registered_off.status_code == 201

    auth_off = {
        "Authorization": (
            "Bearer " + registered_off.json["access_token"]
        ),
    }

    response_off = client_off.post(
        "/api/accounts",
        headers=auth_off,
        json=payload,
    )

    assert response_off.status_code == 403

    # Live trading enabled: account creation is permitted.
    app_on = create_app(
        Settings(
            database_url="sqlite://",
            cors_origins="",
            allow_live_trading=True,
        )
    )

    client_on = app_on.test_client()

    registered_on = client_on.post(
        "/api/auth/register",
        json={
            "email": "live-on@example.com",
            "password": "long-password-123",
        },
    )

    assert registered_on.status_code == 201

    auth_on = {
        "Authorization": (
            "Bearer " + registered_on.json["access_token"]
        ),
    }

    payload_on = {
        **payload,
        "login": "456",
    }

    response_on = client_on.post(
        "/api/accounts",
        headers=auth_on,
        json=payload_on,
    )

    assert response_on.status_code == 201
