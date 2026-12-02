
"""Reconcile assigned account workers without replaying market orders."""


class RecoveryManager:
    """Safely reconcile account terminal state after agent recovery."""

    def reconcile(self, scheduler):
        if scheduler is None:
            return {
                "reconciled": False,
                "assigned_accounts": 0,
                "running_terminals": 0,
                "failed_accounts": 0,
                "errors": ["scheduler_unavailable"],
            }

        try:
            accounts = scheduler.refresh()
        except Exception as exc:
            return {
                "reconciled": False,
                "assigned_accounts": 0,
                "running_terminals": 0,
                "failed_accounts": 0,
                "errors": [
                    "assignment_refresh_failed",
                    type(exc).__name__,
                ],
            }

        if accounts is None:
            return {
                "reconciled": False,
                "assigned_accounts": 0,
                "running_terminals": 0,
                "failed_accounts": 0,
                "errors": ["scheduler_refresh_returned_no_accounts"],
            }

        if isinstance(accounts, dict):
            account_ids = list(accounts.keys())
        else:
            try:
                account_ids = list(accounts)
            except TypeError:
                return {
                    "reconciled": False,
                    "assigned_accounts": 0,
                    "running_terminals": 0,
                    "failed_accounts": 0,
                    "errors": ["invalid_scheduler_account_list"],
                }

        # Normalize account identifiers and avoid duplicate status checks.
        normalized_ids = []
        seen = set()

        for account_id in account_ids:
            if account_id is None:
                continue

            account_id = str(account_id).strip()

            if not account_id or account_id in seen:
                continue

            seen.add(account_id)
            normalized_ids.append(account_id)

        terminals = getattr(scheduler, "terminals", None)

        if terminals is None or not callable(
            getattr(terminals, "status", None)
        ):
            return {
                "reconciled": False,
                "assigned_accounts": len(normalized_ids),
                "running_terminals": 0,
                "failed_accounts": len(normalized_ids),
                "errors": ["terminal_status_unavailable"],
            }

        running = 0
        failed = 0
        errors = []

        for account_id in normalized_ids:
            try:
                status = terminals.status(account_id)

                if status is None:
                    failed += 1
                    errors.append("terminal_status_unknown")
                    continue

                if isinstance(status, dict):
                    status = status.get("status")

                status = str(
                    getattr(status, "value", status)
                ).strip().upper()

                if status == "RUNNING":
                    running += 1
                elif status in {"STOPPED", "NOT_FOUND", "MISSING"}:
                    # Missing/stopped terminals are not started here.
                    # The scheduler owns safe terminal startup.
                    continue
                else:
                    failed += 1
                    errors.append("terminal_state_unrecognized")

            except Exception as exc:
                failed += 1
                errors.append(type(exc).__name__)

        return {
            "reconciled": failed == 0,
            "assigned_accounts": len(normalized_ids),
            "running_terminals": running,
            "failed_accounts": failed,
            "errors": errors,
        }
