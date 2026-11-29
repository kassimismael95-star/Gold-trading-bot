import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AGENT_DIR = ROOT / "services" / "oracle-agent"
sys.path.insert(0, str(AGENT_DIR))

spec = importlib.util.spec_from_file_location(
    "account_scheduler_under_test",
    AGENT_DIR / "account_scheduler.py",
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


class FakeLauncher:
    pass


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

    scheduler = module.AccountScheduler(
        api=FakeAPI(account),
        agent_id="agent-1",
        workspace="/tmp/gold-agent-test",
        terminal_manager=FakeTerminals(),
        terminal_binary="terminal64.exe",
    )
    scheduler.accounts[42] = {
        "id": 42,
        "credential_version": 1,
        "ea_token_version": 1,
        "mode": "demo",
        "symbol": "AUTO",
        "live_trading_allowed": False,
    }

    scheduler.refresh()
    assert scheduler.accounts[42]["credential_version"] == 1

    # The next poll must still detect the config change and defer again.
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
    scheduler = module.AccountScheduler(
        api=FakeAPI(account),
        agent_id="agent-1",
        workspace="/tmp/gold-agent-test-running",
        terminal_manager=FakeTerminals(),
        terminal_binary="terminal64.exe",
    )
    scheduler.accounts[43] = {
        "id": 43,
        "credential_version": 1,
        "ea_token_version": 1,
        "mode": "demo",
        "symbol": "AUTO",
        "live_trading_allowed": False,
    }

    scheduler.refresh()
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
    scheduler = module.AccountScheduler(
        api=FakeAPI(account),
        agent_id="agent-1",
        workspace="/tmp/gold-agent-test-not-stopped",
        terminal_manager=FakeTerminals(),
        terminal_binary="terminal64.exe",
    )
    scheduler.accounts[44] = {
        "id": 44,
        "credential_version": 1,
        "ea_token_version": 1,
        "mode": "demo",
        "symbol": "AUTO",
        "live_trading_allowed": False,
    }

    scheduler.refresh()
    assert scheduler.accounts[44]["credential_version"] == 1
