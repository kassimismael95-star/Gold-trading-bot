
"""Oracle host resource monitoring and conservative MT5 capacity estimates.

recommended_capacity is the estimated TOTAL number of MT5 account terminals
this host can safely support.

The API subtracts accounts already assigned to the agent. Capacity is based
on physical memory, workspace disk capacity, CPU count, and live pressure.

A zero value means do not assign additional accounts. Existing accounts
remain assigned and are not stopped by this monitor.
"""

import logging
import math
import os
import shutil
from pathlib import Path

log = logging.getLogger(__name__)

MIB = 1024 ** 2
GIB = 1024 ** 3

DEFAULT_MEMORY_PER_TERMINAL_MB = 1536
DEFAULT_DISK_PER_TERMINAL_MB = 2048
DEFAULT_TERMINALS_PER_CPU = 2

MAX_RECOMMENDED_CAPACITY = 1000
HOST_MEMORY_RESERVE_GIB = 2
HOST_DISK_RESERVE_GIB = 5
CPU_PRESSURE_LIMIT_PERCENT = 95.0


def _positive_env_int(
    name,
    default,
    minimum=1,
    maximum=1000000,
):
    raw = os.environ.get(name)

    if raw is None or not raw.strip():
        return default

    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        log.warning("Invalid integer environment setting: %s", name)
        return default

    if not minimum <= value <= maximum:
        log.warning("Out-of-range environment setting: %s", name)
        return default

    return value


def _safe_disk_usage(path):
    try:
        return shutil.disk_usage(path)
    except (OSError, ValueError, TypeError):
        return None


def _valid_positive_integer(value, name, minimum=1, maximum=1000000):
    if isinstance(value, bool):
        raise ValueError(f"invalid_{name}")

    try:
        number = float(value)
        integer = int(number)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"invalid_{name}") from exc

    if (
        not math.isfinite(number)
        or number != integer
        or not minimum <= integer <= maximum
    ):
        raise ValueError(f"invalid_{name}")

    return integer


def _count_mt5_terminals():
    """Count visible MT5 terminal processes when psutil is available."""
    try:
        import psutil
    except ImportError:
        return None

    count = 0

    try:
        for process in psutil.process_iter(["name", "exe", "cmdline"]):
            try:
                info = process.info or {}

                name = (info.get("name") or "").lower()
                executable = (info.get("exe") or "").lower()
                command = " ".join(info.get("cmdline") or []).lower()

                combined = " ".join((name, executable, command))

                if (
                    "terminal64.exe" in combined
                    or "terminal.exe" in combined
                ):
                    count += 1

            except (
                psutil.AccessDenied,
                psutil.NoSuchProcess,
                psutil.ZombieProcess,
            ):
                continue

    except Exception:
        log.exception("Unable to inspect MT5 terminal processes")
        return None

    return count


class ResourceMonitor:
    def __init__(
        self,
        memory_per_terminal_mb=None,
        disk_per_terminal_mb=None,
        terminals_per_cpu=None,
        workspace=None,
    ):
        if memory_per_terminal_mb is None:
            memory_per_terminal_mb = _positive_env_int(
                "MT5_MEMORY_PER_TERMINAL_MB",
                DEFAULT_MEMORY_PER_TERMINAL_MB,
                minimum=256,
            )

        if disk_per_terminal_mb is None:
            disk_per_terminal_mb = _positive_env_int(
                "MT5_DISK_PER_TERMINAL_MB",
                DEFAULT_DISK_PER_TERMINAL_MB,
                minimum=256,
            )

        if terminals_per_cpu is None:
            terminals_per_cpu = _positive_env_int(
                "MT5_TERMINALS_PER_CPU",
                DEFAULT_TERMINALS_PER_CPU,
                minimum=1,
                maximum=32,
            )

        self.memory_per_terminal_mb = _valid_positive_integer(
            memory_per_terminal_mb,
            "memory_per_terminal_mb",
            minimum=256,
        )

        self.disk_per_terminal_mb = _valid_positive_integer(
            disk_per_terminal_mb,
            "disk_per_terminal_mb",
            minimum=256,
        )

        self.terminals_per_cpu = _valid_positive_integer(
            terminals_per_cpu,
            "terminals_per_cpu",
            minimum=1,
            maximum=32,
        )

        workspace_value = (
            workspace
            or os.environ.get("AGENT_WORKSPACE")
            or "/"
        )

        try:
            self.workspace = Path(workspace_value).expanduser()
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid_workspace") from exc

    def cpu_count(self):
        try:
            count = os.cpu_count()
        except Exception:
            log.exception("Unable to read CPU count")
            count = None

        return max(1, count or 1)

    def _memory_metrics(self):
        try:
            import psutil

            memory = psutil.virtual_memory()

            total = int(memory.total)
            available = int(memory.available)

            if total > 0 and available >= 0:
                available = min(available, total)
                used = total - available

                return {
                    "memory_total_bytes": total,
                    "memory_available_bytes": available,
                    "memory_percent": min(
                        100.0,
                        max(0.0, float(memory.percent)),
                    ),
                }

        except ImportError:
            pass
        except Exception:
            log.exception("Unable to read memory metrics")

        # Linux fallback when psutil is not installed.
        try:
            values = {}

            for line in Path("/proc/meminfo").read_text().splitlines():
                parts = line.split()

                if len(parts) >= 2:
                    values[parts[0].rstrip(":")] = (
                        int(parts[1]) * 1024
                    )

            total = values.get("MemTotal")
            available = values.get("MemAvailable")

            if total and available is not None and total > 0:
                available = min(max(0, available), total)
                used = total - available

                return {
                    "memory_total_bytes": total,
                    "memory_available_bytes": available,
                    "memory_percent": round(
                        (used / total) * 100,
                        2,
                    ),
                }

        except (OSError, ValueError, IndexError):
            log.exception("Unable to read Linux memory metrics")

        # Unknown memory must not be treated as unlimited capacity.
        return {
            "memory_total_bytes": 0,
            "memory_available_bytes": 0,
            "memory_percent": 100.0,
        }

    def _cpu_percent(self):
        try:
            import psutil

            value = float(psutil.cpu_percent(interval=0.2))

            if not math.isfinite(value):
                return 100.0

            return min(100.0, max(0.0, value))

        except ImportError:
            # CPU pressure cannot be measured without psutil.
            # Capacity still uses the conservative CPU-count limit.
            return None

        except Exception:
            log.exception("Unable to read CPU metrics")
            return 100.0

    def _process_count(self):
        try:
            import psutil

            return len(psutil.pids())

        except ImportError:
            pass

        except Exception:
            log.exception("Unable to read process count")

        try:
            return sum(
                1
                for entry in os.listdir("/proc")
                if entry.isdigit()
            )

        except OSError:
            return 0

    def _capacity(
        self,
        memory_total,
        disk_total,
        cpu_count,
        memory_available=None,
        disk_free=None,
        cpu_percent=None,
    ):
        """Return total sustainable terminal count, or zero under pressure."""
        if memory_total <= 0 or disk_total <= 0:
            return 0

        if memory_available is not None:
            if memory_available < self.memory_per_terminal_mb * MIB:
                return 0

        if disk_free is not None:
            if disk_free < self.disk_per_terminal_mb * MIB:
                return 0

        if cpu_percent is not None:
            if (
                not math.isfinite(float(cpu_percent))
                or cpu_percent >= CPU_PRESSURE_LIMIT_PERCENT
            ):
                return 0

        usable_memory = max(
            0,
            memory_total - HOST_MEMORY_RESERVE_GIB * GIB,
        )

        usable_disk = max(
            0,
            disk_total - HOST_DISK_RESERVE_GIB * GIB,
        )

        memory_capacity = (
            usable_memory
            // (self.memory_per_terminal_mb * MIB)
        )

        disk_capacity = (
            usable_disk
            // (self.disk_per_terminal_mb * MIB)
        )

        cpu_capacity = (
            max(0, cpu_count) * self.terminals_per_cpu
        )

        return max(
            0,
            min(
                int(memory_capacity),
                int(disk_capacity),
                int(cpu_capacity),
                MAX_RECOMMENDED_CAPACITY,
            ),
        )

    def sample(self):
        cpu_count = self.cpu_count()
        memory = self._memory_metrics()

        disk = _safe_disk_usage(self.workspace)

        if disk is None:
            disk = _safe_disk_usage("/")

        disk_total = int(disk.total) if disk else 0
        disk_free = int(disk.free) if disk else 0

        memory_total = int(memory["memory_total_bytes"])
        memory_available = int(memory["memory_available_bytes"])

        cpu_percent = self._cpu_percent()

        capacity = self._capacity(
            memory_total=memory_total,
            disk_total=disk_total,
            cpu_count=cpu_count,
            memory_available=memory_available,
            disk_free=disk_free,
            cpu_percent=cpu_percent,
        )

        metrics = {
            "cpu_count": cpu_count,
            "cpu_percent": cpu_percent,
            "memory_total_bytes": memory_total,
            "memory_available_bytes": memory_available,
            "memory_percent": float(memory["memory_percent"]),
            "process_count": self._process_count(),
            "disk_free_bytes": disk_free,
            "recommended_capacity": capacity,
        }

        terminal_count = _count_mt5_terminals()

        if terminal_count is not None:
            metrics["mt5_terminal_processes"] = terminal_count

        return metrics

    def account_capacity(self, configured_limit):
        limit = _valid_positive_integer(
            configured_limit,
            "configured_capacity",
            minimum=1,
        )

        return min(
            limit,
            MAX_RECOMMENDED_CAPACITY,
        )
