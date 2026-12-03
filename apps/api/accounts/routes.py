
# ============================================================
# ACCOUNT COMMANDS
# ============================================================

@bp.post("/<int:account_id>/commands")
@jwt_required()
@owner_account
def command(account):
    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify(error="invalid_request_body"), 400

    name = data.get("command")

    if not isinstance(name, str):
        return jsonify(error="invalid_command"), 400

    name = name.strip().upper()

    # Only these four commands are supported.
    # EMERGENCY_STOP and EMERGENCY_RESET are removed.
    supported_commands = {
        "START",
        "STOP",
        "CLOSE_ALL",
        "SETTINGS",
    }

    if name not in supported_commands:
        return jsonify(error="unsupported_command"), 400

    if account.is_deleted:
        return jsonify(error="account_is_being_removed"), 409

    payload = data.get("payload", {})

    if not isinstance(payload, dict):
        return jsonify(
            error="command_payload_must_be_object"
        ), 400

    # --------------------------------------------------------
    # START: validate live-trading permission, licence and
    # saved account credentials.
    # --------------------------------------------------------

    if name == "START":
        if (
            account.mode == "live"
            and not live_trading_allowed()
        ):
            return jsonify(
                error="live_trading_disabled_by_server"
            ), 403

        if not can_start_new_entries(account.owner_id):
            return jsonify(
                error="active_licence_or_subscription_required"
            ), 403

        credential = AccountCredential.query.filter_by(
            account_id=account.id,
            revoked=False,
        ).first()

        if credential is None:
            return jsonify(
                error="active_account_credentials_required"
            ), 409

    # --------------------------------------------------------
    # SETTINGS: validate supported EA settings.
    # --------------------------------------------------------

    if name == "SETTINGS":
        allowed = {
            "max_positions",
            "one_entry_per_m1_bar",
        }

        unsupported = set(payload.keys()) - allowed

        if unsupported:
            return jsonify(
                error="unsupported_setting_for_current_ea",
                keys=sorted(unsupported),
                supported=sorted(allowed),
            ), 400

        current = {
            "max_positions": 0,
            "one_entry_per_m1_bar": False,
        }

        previous = account.risk_settings or {}

        if isinstance(previous, dict):
            for key in current:
                if key in previous:
                    current[key] = previous[key]

        if "max_positions" in payload:
            value = payload["max_positions"]

            if isinstance(value, bool):
                return jsonify(
                    error="integer_setting_required",
                    key="max_positions",
                ), 400

            try:
                number = float(value)
            except (TypeError, ValueError, OverflowError):
                return jsonify(
                    error="invalid_setting_value",
                    key="max_positions",
                ), 400

            if (
                not number.is_integer()
                or number < 0
                or number > 18
            ):
                return jsonify(
                    error="setting_out_of_range",
                    key="max_positions",
                    min=0,
                    max=18,
                ), 400

            current["max_positions"] = int(number)

        if "one_entry_per_m1_bar" in payload:
            value = payload["one_entry_per_m1_bar"]

            if not isinstance(value, bool):
                return jsonify(
                    error="boolean_setting_required",
                    key="one_entry_per_m1_bar",
                ), 400

            current["one_entry_per_m1_bar"] = value

        account.risk_settings = current
        payload = current

    # --------------------------------------------------------
    # Update desired account state.
    # --------------------------------------------------------

    if name == "START":
        account.desired_state = "RUNNING"

    elif name in ("STOP", "CLOSE_ALL"):
        account.desired_state = "STOPPED"

    # --------------------------------------------------------
    # Queue the command for the existing EA.
    # --------------------------------------------------------

    row = Command(
        account_id=account.id,
        command=name,
        payload=payload,
    )

    db.session.add(row)

    record_account_audit(
        "account.command.queued",
        current_user().id,
        account.id,
        {"command": name},
    )

    try:
        db.session.commit()

    except Exception:
        db.session.rollback()

        current_app.logger.exception(
            "Account command could not be queued"
        )

        return jsonify(
            error="command_queue_failed"
        ), 500

    return jsonify(
        command_id=row.id,
        status=row.status,
        desired_state=account.desired_state,
    ), 202
