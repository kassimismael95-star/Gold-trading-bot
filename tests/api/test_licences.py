from datetime import datetime, timedelta, timezone

from apps.api.app import create_app
from apps.api.config import Settings
from apps.api.extensions import db
from apps.api.models import User, Entitlement


def client_and_user(email):
    app = create_app(
        Settings(
            database_url="sqlite://",
            cors_origins="",
        )
    )

    client = app.test_client()

    response = client.post(
        "/api/auth/register",
        json={
            "email": email,
            "password": "long-password-123",
        },
    )

    assert response.status_code in (200, 201), response.get_json()

    access_token = response.get_json()["access_token"]

    headers = {
        "Authorization": f"Bearer {access_token}",
    }

    return app, client, headers


def test_trial_first_and_second_after_cooldown():
    app, client, headers = client_and_user(
        "trial@example.com"
    )

    first_activation = client.post(
        "/api/licences/activate",
        headers=headers,
        json={"code": "BOSSMODE01D"},
    )

    assert first_activation.status_code == 201

    immediate_second_activation = client.post(
        "/api/licences/activate",
        headers=headers,
        json={"code": "BOSSMODE01D"},
    )

    assert immediate_second_activation.status_code == 409

    with app.app_context():
        user = User.query.filter_by(
            email="trial@example.com"
        ).first()

        assert user is not None

        entitlement = Entitlement.query.filter_by(
            user_id=user.id,
            code="BOSSMODE01D",
        ).first()

        assert entitlement is not None

        # Simulate the first trial having expired more than
        # the required 96-hour cooldown ago.
        entitlement.expires_at = (
            datetime.now(timezone.utc)
            - timedelta(hours=97)
        )

        db.session.commit()

    second_activation = client.post(
        "/api/licences/activate",
        headers=headers,
        json={"code": "BOSSMODE01D"},
    )

    assert second_activation.status_code == 201

    third_activation = client.post(
        "/api/licences/activate",
        headers=headers,
        json={"code": "BOSSMODE01D"},
    )

    # The trial may be activated at most twice.
    assert third_activation.status_code == 409


def test_vip_activation_requires_admin_assignment():
    app, client, headers = client_and_user(
        "vip-assigned@example.com"
    )

    response = client.post(
        "/api/licences/activate",
        headers=headers,
        json={"code": "BOSSMODE98"},
    )

    assert response.status_code == 403

    with app.app_context():
        user = User.query.filter_by(
            email="vip-assigned@example.com"
        ).first()

        assert user is not None

        entitlement_count = Entitlement.query.filter_by(
            user_id=user.id,
            code="BOSSMODE98",
        ).count()

        assert entitlement_count == 0
