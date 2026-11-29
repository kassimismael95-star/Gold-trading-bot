import importlib.util
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
RESOURCE_MONITOR_PATH = (
    PROJECT_ROOT / "services" / "oracle-agent" / "resource_monitor.py"
)

spec = importlib.util.spec_from_file_location(
    "resource_monitor", RESOURCE_MONITOR_PATH
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_resource_monitor_returns_bounded_capacity_and_safe_metrics():
    result = module.ResourceMonitor().sample()

    assert result["cpu_count"] >= 1
    # Zero is valid: it means the host must receive no new account assignments.
    assert 0 <= result["recommended_capacity"] <= 1000
    assert result["disk_free_bytes"] >= 0


def test_capacity_returns_zero_when_host_resources_are_unknown():
    monitor = module.ResourceMonitor()

    assert monitor._capacity(
        memory_total=0,
        disk_total=100 * module.GIB,
        cpu_count=4,
    ) == 0


def test_capacity_returns_zero_when_live_resources_are_under_pressure():
    monitor = module.ResourceMonitor()
    one_terminal_memory = monitor.memory_per_terminal_mb * module.MIB
    one_terminal_disk = monitor.disk_per_terminal_mb * module.MIB

    assert monitor._capacity(
        memory_total=16 * module.GIB,
        disk_total=100 * module.GIB,
        cpu_count=4,
        memory_available=one_terminal_memory - 1,
        disk_free=100 * module.GIB,
        cpu_percent=20.0,
    ) == 0

    assert monitor._capacity(
        memory_total=16 * module.GIB,
        disk_total=100 * module.GIB,
        cpu_count=4,
        memory_available=8 * module.GIB,
        disk_free=one_terminal_disk - 1,
        cpu_percent=20.0,
    ) == 0

    assert monitor._capacity(
        memory_total=16 * module.GIB,
        disk_total=100 * module.GIB,
        cpu_count=4,
        memory_available=8 * module.GIB,
        disk_free=50 * module.GIB,
        cpu_percent=96.0,
    ) == 0


def test_capacity_estimates_a_positive_total_when_resources_are_healthy():
    monitor = module.ResourceMonitor()

    capacity = monitor._capacity(
        memory_total=16 * module.GIB,
        disk_total=100 * module.GIB,
        cpu_count=4,
        memory_available=8 * module.GIB,
        disk_free=50 * module.GIB,
        cpu_percent=30.0,
    )

    assert 1 <= capacity <= 1000
