from apps.api.app import create_app
from apps.api.config import Settings


def test_ea_permission_and_ack_flow():
    app = create_app(
        Settings(
            database_url="sqlite://",
            cors_origins="",
            agent_shared_secret="agent-secret",
        )
    )

    client = app.test_client()

    registered = client.post(
        "/api/auth/register",
        json={
            "email": "ea@example.com",
            "password": "long-password-123",
        },
    )

    assert registered.status_code == 201

    auth = {
        "Authorization": (
            "Bearer " + registered.json["access_token"]
        ),
    }

    account_response = client.post(
        "/api/accounts",
        headers=auth,
        json={
            "label": "Demo",
            "login": "123",
            "server": "Exness-MT5Trial",
            "mt5_password": "demo-password",
        },
    )

    assert account_response.status_code == 201

    account = account_response.json["account"]
    account_id = account["id"]
    ea_token = account_response.json["ea_token"]

    ea_headers = {
        "X-EA-Token": ea_token,
    }

    # Without an active entitlement, EA entry permission is denied.
    permission_before = client.get(
        f"/api/ea/permission?account_id={account_id}",
        headers=ea_headers,
    )

    assert permission_before.status_code == 200
    assert permission_before.json["entries_allowed"] is False

    # Activate the user's trial entitlement.
    activation = client.post(
        "/api/licences/activate",
        headers=auth,
        json={"code": "BOSSMODE01D"},
    )

    assert activation.status_code == 201

    # Queue the START command for the account.
    command_response = client.post(
        f"/api/accounts/{account_id}/commands",
        headers=auth,
        json={"command": "START"},
    )

    assert command_response.status_code in (200, 201, 202)

    # EA retrieves its pending command.
    next_response = client.get(
        f"/api/ea/next?account_id={account_id}",
        headers=ea_headers,
    )

    assert next_response.status_code == 200

    command = next_response.json["command"]

    assert command is not None
    assert command["command"] == "START"

    # With an active entitlement, entry permission is enabled.
    permission_after = client.get(
        f"/api/ea/permission?account_id={account_id}",
        headers=ea_headers,
    )

    assert permission_after.status_code == 200
    assert permission_after.json["entries_allowed"] is True

    # EA acknowledges that it applied the command.
    acknowledgement = client.post(
        "/api/ea/ack",
        headers=ea_headers,
        json={
            "account_id": account_id,
            "command_id": command["id"],
            "result": {
                "applied": True,
            },
        },
    )

    assert acknowledgement.status_code == 200
