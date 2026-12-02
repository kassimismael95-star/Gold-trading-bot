import importlib.util
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
AGENT_DIR = ROOT / "services" / "oracle-agent"

if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

spec = importlib.util.spec_from_file_location(
    "account_scheduler_under_test",
    AGENT_DIR / "account_scheduler.py",
)

if spec is None or spec.loader is None:
    raise ImportError(
        f"Could not load account_scheduler.py from {AGENT_DIR}"
    )

module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class FakeAPI:
    def __init__(self, account):
        self.account = account

    def accounts(self, agent_id):
        return [self.account]


class FakeTerminals:
    def bind(self, account_id, path):
        pass

    def status(self, account_id):
        return "RUNNING"


def create_scheduler(account, account_id, workspace):
    scheduler = module.AccountScheduler(
        api=FakeAPI(account),
        agent_id="agent-1",
        workspace=workspace,
        terminal_manager=FakeTerminals(),
        terminal_binary="terminal64.exe",
    )

    # Simulate the scheduler's previously applied account snapshot.
    scheduler.accounts[account_id] = {
        "id": account_id,
        "credential_version": 1,
        "ea_token_version": 1,
        "mode": "demo",
        "symbol": "AUTO",
        "live_trading_allowed": False,
    }

    return scheduler


def test_deferred_reconfiguration_keeps_old_snapshot_until_flat():
    account = {
        "id": 42,
        "credential_version": 2,
        "ea_token_version": 1,
        "mode": "demo",
        "symbol": "AUTO",
        "live_trading_allowed": False,
        "open_positions_count": 1,
        "telemetry_recent": True,
        "broker_connected": True,
        "credential_ready": True,
        "desired_state": "STOPPED",
        "entries_enabled": False,
    }

    scheduler = create_scheduler(
        account,
        account_id=42,
        workspace="/tmp/gold-agent-test",
    )

    scheduler.refresh()

    # The old configuration must remain applied while positions are open.
    assert scheduler.accounts[42]["credential_version"] == 1

    # The next poll must continue to detect and defer the change.
    scheduler.refresh()

    assert scheduler.accounts[42]["credential_version"] == 1


def test_reconfiguration_waits_for_customer_stop_even_when_flat():
    account = {
        "id": 43,
        "credential_version": 2,
        "ea_token_version": 1,
        "mode": "demo",
        "symbol": "AUTO",
        "live_trading_allowed": False,
        "open_positions_count": 0,
        "telemetry_recent": True,
        "broker_connected": True,
        "credential_ready": True,
        "desired_state": "RUNNING",
        "entries_enabled": True,
    }

    scheduler = create_scheduler(
        account,
        account_id=43,
        workspace="/tmp/gold-agent-test-running",
    )

    scheduler.refresh()

    # Being flat is not enough: the customer must stop the EA first.
    assert scheduler.accounts[43]["credential_version"] == 1


def test_reconfiguration_waits_for_ea_stop_heartbeat():
    account = {
        "id": 44,
        "credential_version": 2,
        "ea_token_version": 1,
        "mode": "demo",
        "symbol": "AUTO",
        "live_trading_allowed": False,
        "open_positions_count": 0,
        "telemetry_recent": True,
        "broker_connected": True,
        "credential_ready": True,
        "desired_state": "STOPPED",
        "entries_enabled": True,
    }

    scheduler = create_scheduler(
        account,
        account_id=44,
        workspace="/tmp/gold-agent-test-not-stopped",
    )

    scheduler.refresh()

    # The EA has not confirmed that entries are stopped.
    assert scheduler.accounts[44]["credential_version"] == 1
