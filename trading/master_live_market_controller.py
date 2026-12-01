
import asyncio
import inspect
import math
from typing import Any, Callable, Dict, Optional

from trading.position_manager import PositionManager, get_position_value


class MasterLiveMarketController:
    """
    Coordinates independent management of broker-confirmed positions.

    This controller is strictly post-entry:
    - It does not open trades.
    - It does not approve, reject, delay, or filter entries.
    - It manages only positions confirmed by the broker.
    - It keeps position identity scoped to the account.
    - It changes internal broker-state records only after verification.
    """

    def __init__(
        self,
        position_manager: Optional[PositionManager] = None,
        intelligence_evaluator: Optional[Callable] = None,
        broker_action: Optional[Callable] = None,
        broker_snapshot: Optional[Callable] = None
    ):
        self.position_manager = position_manager or PositionManager()

        self.intelligence_evaluator = intelligence_evaluator
        self.broker_action = broker_action
        self.broker_snapshot = broker_snapshot

        self.account_locks: Dict[str, asyncio.Lock] = {}
        self.last_market_snapshots: Dict[str, Dict[str, Any]] = {}

        self.running = False
        self.last_errors: Dict[str, str] = {}

    @staticmethod
    def _normalise_account_id(account_id):
        if account_id is None:
            raise ValueError("account_id is required")

        account_id = str(account_id).strip()

        if not account_id:
            raise ValueError("account_id cannot be empty")

        return account_id

    @staticmethod
    def _normalise_position_id(position_id):
        if position_id is None:
            raise ValueError("Broker position ID is required")

        position_id = str(position_id).strip()

        if not position_id:
            raise ValueError("Broker position ID cannot be empty")

        return position_id

    def _account_lock(self, account_id):
        account_id = self._normalise_account_id(account_id)

        if account_id not in self.account_locks:
            self.account_locks[account_id] = asyncio.Lock()

        return self.account_locks[account_id]

    @staticmethod
    async def _resolve(value):
        if inspect.isawaitable(value):
            return await value

        return value

    @staticmethod
    def _read_number(position, *names):
        value = get_position_value(position, *names)

        if value is None:
            return None

        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(
                f"Invalid numeric broker field: {names[0]}"
            )

        if not math.isfinite(number):
            raise ValueError(
                f"Non-finite broker field: {names[0]}"
            )

        return number

    @staticmethod
    def _validate_position_collection(positions):
        if positions is None:
            raise RuntimeError(
                "Broker did not provide a position snapshot"
            )

        if isinstance(positions, (str, bytes, dict)):
            raise TypeError(
                "Broker positions must be a list or tuple of positions"
            )

        try:
            return list(positions)
        except TypeError as exc:
            raise TypeError(
                "Broker positions must be iterable"
            ) from exc

    @staticmethod
    def _action_was_rejected(result):
        """
        Detect explicit broker/API rejection.

        A response that merely lacks a success field is not treated
        as proof of execution. Broker-state verification is still
        mandatory after this check.
        """
        if result is False:
            return True

        if isinstance(result, dict):
            if result.get("success") is False:
                return True

            if result.get("accepted") is False:
                return True

            if result.get("rejected") is True:
                return True

            status = str(result.get("status", "")).strip().lower()

            if status in {
                "failed",
                "failure",
                "rejected",
                "error",
                "cancelled"
            }:
                return True

        return False

    @staticmethod
    def _validate_decision(decision):
        if not isinstance(decision, dict):
            raise TypeError(
                "Intelligence evaluator must return a dictionary"
            )

        allowed = {
            "momentum_state",
            "reversal_state",
            "stop_loss",
            "take_profit",
            "partial_close_volume",
            "close_position",
            "reason"
        }

        unknown = set(decision) - allowed

        if unknown:
            raise ValueError(
                "Intelligence evaluator returned unsupported fields: "
                + ", ".join(sorted(str(item) for item in unknown))
            )

        if "close_position" in decision:
            if not isinstance(decision["close_position"], bool):
                raise TypeError("close_position must be a boolean")

        for field in (
            "stop_loss",
            "take_profit",
            "partial_close_volume"
        ):
            value = decision.get(field)

            if value is None:
                continue

            try:
                number = float(value)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(
                    f"{field} must be numeric"
                ) from exc

            if not math.isfinite(number) or number <= 0:
                raise ValueError(
                    f"{field} must be a finite positive number"
                )

        return decision

    def register_confirmed_position(self, account_id, broker_position):
        """
        Register a position only after it exists at the broker.
        """
        account_id = self._normalise_account_id(account_id)

        if broker_position is None:
            raise ValueError("Broker position is required")

        position_id = get_position_value(
            broker_position,
            "id",
            "position_id",
            "ticket"
        )

        self._normalise_position_id(position_id)

        return self.position_manager.register_broker_position(
            account_id,
            broker_position
        )

    def reconcile_account_positions(self, account_id, broker_positions):
        """
        Reconcile internal records against a successfully obtained
        broker snapshot.

        The complete snapshot is validated before any missing
        positions are marked closed. Invalid or duplicate IDs cause
        reconciliation to stop rather than risking false closures.
        """
        account_id = self._normalise_account_id(account_id)
        broker_positions = self._validate_position_collection(
            broker_positions
        )

        broker_ids = set()

        # Validate every identity before changing internal state.
        for broker_position in broker_positions:
            position_id = get_position_value(
                broker_position,
                "id",
                "position_id",
                "ticket"
            )

            position_id = self._normalise_position_id(position_id)

            if position_id in broker_ids:
                raise RuntimeError(
                    f"Duplicate broker position ID in snapshot: {position_id}"
                )

            broker_ids.add(position_id)

        # Register or refresh all broker-confirmed positions.
        for broker_position in broker_positions:
            self.position_manager.register_broker_position(
                account_id,
                broker_position
            )

        tracked = self.position_manager.get_account_positions(
            account_id
        )

        closed_count = 0

        for position_id in list(tracked.keys()):
            if str(position_id) not in broker_ids:
                self.position_manager.mark_closed(
                    position_id,
                    "position_absent_from_successful_broker_snapshot",
                    account_id=account_id
                )
                closed_count += 1

        remaining = self.position_manager.get_account_positions(
            account_id
        )

        return {
            "account_id": account_id,
            "broker_position_count": len(broker_ids),
            "tracked_position_count": len(remaining),
            "positions_marked_closed": closed_count,
            "reconciled": True
        }

    async def publish_market_snapshot(self, account_id, snapshot):
        """
        Store market data for post-entry position supervision only.
        """
        account_id = self._normalise_account_id(account_id)

        if not isinstance(snapshot, dict):
            raise TypeError(
                "Market snapshot must be a dictionary"
            )

        self.last_market_snapshots[account_id] = dict(snapshot)

        return {
            "account_id": account_id,
            "snapshot_received": True
        }

    async def evaluate_account(self, account_id, market_snapshot=None):
        """
        Evaluate and manage broker-confirmed positions for one account.

        This method does not participate in the entry process.
        """
        account_id = self._normalise_account_id(account_id)

        if self.intelligence_evaluator is None:
            raise RuntimeError(
                "Intelligence evaluator is not configured"
            )

        if market_snapshot is None:
            market_snapshot = self.last_market_snapshots.get(account_id)

        if market_snapshot is None:
            raise RuntimeError(
                "No market snapshot is available"
            )

        if not isinstance(market_snapshot, dict):
            raise TypeError(
                "Market snapshot must be a dictionary"
            )

        results = []

        async with self._account_lock(account_id):
            positions = self.position_manager.get_account_positions(
                account_id
            )

            for position_id, state in list(positions.items()):
                position_id = self._normalise_position_id(position_id)

                try:
                    decision = await self._resolve(
                        self.intelligence_evaluator(
                            state,
                            market_snapshot
                        )
                    )

                    decision = self._validate_decision(decision)

                    # These are observational management states.
                    # They do not control or alter entry decisions.
                    if decision.get("momentum_state") is not None:
                        state.momentum_state = str(
                            decision["momentum_state"]
                        )

                    if decision.get("reversal_state") is not None:
                        state.reversal_state = str(
                            decision["reversal_state"]
                        )

                    plan = self.position_manager.create_management_plan(
                        position_id=position_id,
                        account_id=account_id,
                        new_stop_loss=decision.get("stop_loss"),
                        new_take_profit=decision.get("take_profit"),
                        partial_close_volume=decision.get(
                            "partial_close_volume"
                        ),
                        close_position=decision.get(
                            "close_position",
                            False
                        ),
                        reason=decision.get("reason")
                    )

                    if not isinstance(plan, dict):
                        raise TypeError(
                            "PositionManager returned an invalid plan"
                        )

                    # Enforce the account and position identity from
                    # the current account-scoped evaluation.
                    plan["account_id"] = account_id
                    plan["position_id"] = position_id

                    if self._plan_has_actions(plan):
                        execution_result = await self.execute_plan(plan)
                    else:
                        execution_result = {
                            "executed": False,
                            "reason": "no_management_action_requested"
                        }

                    results.append({
                        "position_id": position_id,
                        "decision": decision,
                        "plan": plan,
                        "execution": execution_result
                    })

                    self.last_errors.pop(
                        f"{account_id}:{position_id}",
                        None
                    )

                except Exception as exc:
                    error_key = f"{account_id}:{position_id}"
                    self.last_errors[error_key] = str(exc)

                    results.append({
                        "position_id": position_id,
                        "error": str(exc),
                        "executed": False
                    })

        return {
            "account_id": account_id,
            "positions_evaluated": len(results),
            "results": results
        }

    @staticmethod
    def _plan_has_actions(plan):
        return any((
            bool(plan.get("close_position")),
            plan.get("partial_close_volume") is not None,
            plan.get("stop_loss") is not None,
            plan.get("take_profit") is not None
        ))

    async def execute_plan(self, plan):
        """
        Execute one account-scoped position-management action.

        Broker confirmation is obtained from a fresh account snapshot.
        Internal position state is updated only after verification.
        """
        if not isinstance(plan, dict):
            raise TypeError("Management plan must be a dictionary")

        if self.broker_action is None:
            raise RuntimeError(
                "Broker action adapter is not configured"
            )

        if self.broker_snapshot is None:
            raise RuntimeError(
                "Broker snapshot adapter is not configured"
            )

        account_id = self._normalise_account_id(
            plan.get("account_id")
        )

        position_id = self._normalise_position_id(
            plan.get("position_id")
        )

        # Capture the pre-action state using both account and ticket.
        original = self.position_manager.get_position(
            position_id,
            account_id=account_id
        )

        if original is None:
            raise RuntimeError(
                "Position is no longer tracked for this account"
            )

        if plan.get("close_position"):
            action = "close"
            payload = {}

        elif plan.get("partial_close_volume") is not None:
            action = "partial_close"

            requested_volume = float(
                plan["partial_close_volume"]
            )

            if (
                not math.isfinite(requested_volume)
                or requested_volume <= 0
                or requested_volume >= float(original.volume)
            ):
                raise ValueError(
                    "Partial-close volume must be positive and "
                    "smaller than the current position volume"
                )

            payload = {
                "volume": requested_volume
            }

        else:
            action = "modify"
            payload = {
                "stop_loss": plan.get("stop_loss"),
                "take_profit": plan.get("take_profit")
            }

            if (
                payload["stop_loss"] is None
                and payload["take_profit"] is None
            ):
                return {
                    "executed": False,
                    "reason": "no_modification_requested"
                }

        action_result = await self._resolve(
            self.broker_action(
                account_id,
                position_id,
                action,
                payload
            )
        )

        if self._action_was_rejected(action_result):
            raise RuntimeError(
                f"Broker explicitly rejected the {action} action"
            )

        # An API acknowledgement is not sufficient. Obtain a fresh
        # broker snapshot to verify the actual position state.
        broker_positions = await self._resolve(
            self.broker_snapshot(account_id)
        )

        broker_positions = self._validate_position_collection(
            broker_positions
        )

        confirmed_position = None
        seen_ids = set()

        for position in broker_positions:
            broker_id = get_position_value(
                position,
                "id",
                "position_id",
                "ticket"
            )

            broker_id = self._normalise_position_id(broker_id)

            if broker_id in seen_ids:
                raise RuntimeError(
                    "Broker verification snapshot contains duplicate IDs"
                )

            seen_ids.add(broker_id)

            if broker_id == position_id:
                confirmed_position = position

        if action == "close":
            if confirmed_position is not None:
                raise RuntimeError(
                    "Broker still reports the position as open"
                )

            self.position_manager.mark_closed(
                position_id,
                plan.get("reason") or "controller_close",
                account_id=account_id
            )

            return {
                "executed": True,
                "verified": True,
                "action": action,
                "broker_result": action_result
            }

        if confirmed_position is None:
            raise RuntimeError(
                "Position disappeared during verification; "
                "the requested modification was not confirmed"
            )

        actual_sl = self._read_number(
            confirmed_position,
            "stop_loss",
            "sl"
        )

        actual_tp = self._read_number(
            confirmed_position,
            "take_profit",
            "tp"
        )

        actual_volume = self._read_number(
            confirmed_position,
            "volume",
            "lots"
        )

        if actual_volume is None or actual_volume <= 0:
            raise RuntimeError(
                "Broker returned an invalid remaining position volume"
            )

        if action == "modify":
            requested_sl = plan.get("stop_loss")
            requested_tp = plan.get("take_profit")

            if requested_sl is not None:
                requested_sl = float(requested_sl)

                if (
                    actual_sl is None
                    or abs(actual_sl - requested_sl) > 1e-8
                ):
                    raise RuntimeError(
                        "Broker stop-loss change was not verified"
                    )

            if requested_tp is not None:
                requested_tp = float(requested_tp)

                if (
                    actual_tp is None
                    or abs(actual_tp - requested_tp) > 1e-8
                ):
                    raise RuntimeError(
                        "Broker take-profit change was not verified"
                    )

        if action == "partial_close":
            original_volume = float(original.volume)

            requested_reduction = float(
                payload["volume"]
            )

            actual_reduction = original_volume - actual_volume

            tolerance = max(
                1e-8,
                abs(original_volume) * 1e-6
            )

            if actual_reduction <= tolerance:
                raise RuntimeError(
                    "Partial close was not verified by broker volume"
                )

            if actual_reduction + tolerance < requested_reduction:
                raise RuntimeError(
                    "Broker-reported volume reduction is smaller "
                    "than the requested partial close"
                )

        self.position_manager.confirm_broker_update(
            position_id=position_id,
            account_id=account_id,
            stop_loss=actual_sl,
            take_profit=actual_tp,
            remaining_volume=actual_volume,
            partial_close=(action == "partial_close")
        )

        return {
            "executed": True,
            "verified": True,
            "action": action,
            "broker_result": action_result,
            "verified_stop_loss": actual_sl,
            "verified_take_profit": actual_tp,
            "verified_volume": actual_volume
        }

    async def run_account_cycle(self, account_id, market_snapshot):
        """
        Run one post-entry management cycle for an account.

        The caller supplies the latest market snapshot. This method
        does not start an independent infinite loop or open trades.
        """
        account_id = self._normalise_account_id(account_id)

        await self.publish_market_snapshot(
            account_id,
            market_snapshot
        )

        return await self.evaluate_account(
            account_id,
            market_snapshot
        )

    def get_account_status(self, account_id):
        account_id = self._normalise_account_id(account_id)

        positions = self.position_manager.get_account_positions(
            account_id
        )

        return {
            "account_id": account_id,
            "active_positions": len(positions),
            "positions": {
                position_id: {
                    "symbol": state.symbol,
                    "direction": state.direction,
                    "entry_price": state.entry_price,
                    "volume": state.volume,
                    "initial_stop_loss": state.initial_stop_loss,
                    "current_stop_loss": state.current_stop_loss,
                    "initial_take_profit": state.initial_take_profit,
                    "current_take_profit": state.current_take_profit,
                    "current_unrealised_profit": (
                        state.current_unrealised_profit
                    ),
                    "maximum_unrealised_profit": (
                        state.maximum_unrealised_profit
                    ),
                    "momentum_state": state.momentum_state,
                    "reversal_state": state.reversal_state,
                    "management_state": state.management_state
                }
                for position_id, state in positions.items()
            }
        }
