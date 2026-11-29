
"""Oracle host resource monitoring and conservative MT5 capacity estimates.

recommended_capacity is the estimated TOTAL number of account terminals
the host can safely support, not the number of currently free slots.

The API uses this value together with the number of accounts already
assigned to the agent to decide whether more accounts can be allocated.
"""

import logging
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


def _positive_env_int(name, default, minimum=1, maximum=1000000):
    raw = os.environ.get(name)

    if raw is None or not raw.strip():
        return default

    try:
        value = int(raw)
    except (TypeError, ValueError):
        log.warning("Invalid integer environment setting: %s", name)
        return default

    if not minimum <= value <= maximum:
        log.warning("Out-of-range environment setting: %s", name)
        return default

    return value


def _safe_disk_usage(path):
    try:
        return shutil.disk_usage(path)
    except (OSError, ValueError):
        return None


def _count_mt5_terminals():
    """Count visible MT5 terminal processes where process inspection exists."""
    try:
        import psutil
    except ImportError:
        return None

    count = 0

    try:
        for process in psutil.process_iter(["name", "exe", "cmdline"]):
            try:
                name = (process.info.get("name") or "").lower()
                executable = (process.info.get("exe") or "").lower()
                command = " ".join(
                    process.info.get("cmdline") or []
                ).lower()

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
        self.memory_per_terminal_mb = (
            memory_per_terminal_mb
            or _positive_env_int(
                "MT5_MEMORY_PER_TERMINAL_MB",
                DEFAULT_MEMORY_PER_TERMINAL_MB,
                minimum=256,
            )
        )

        self.disk_per_terminal_mb = (
            disk_per_terminal_mb
            or _positive_env_int(
                "MT5_DISK_PER_TERMINAL_MB",
                DEFAULT_DISK_PER_TERMINAL_MB,
                minimum=256,
            )
        )

        self.terminals_per_cpu = (
            terminals_per_cpu
            or _positive_env_int(
                "MT5_TERMINALS_PER_CPU",
                DEFAULT_TERMINALS_PER_CPU,
                minimum=1,
                maximum=32,
            )
        )

        self.workspace = Path(
            workspace or os.environ.get("AGENT_WORKSPACE", "/")
        )

    def cpu_count(self):
        return max(1, os.cpu_count() or 1)

    def _memory_metrics(self):
        try:
            import psutil

            memory = psutil.virtual_memory()

            return {
                "memory_total_bytes": int(memory.total),
                "memory_available_bytes": int(memory.available),
                "memory_percent": float(memory.percent),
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
                    values[parts[0].rstrip(":")] = int(parts[1]) * 1024

            total = values.get("MemTotal")
            available = values.get("MemAvailable")

            if total and available is not None:
                used = max(0, total - available)

                return {
                    "memory_total_bytes": total,
                    "memory_available_bytes": available,
                    "memory_percent": round(
                        (used / total) * 100,
                        2,
                    ),
                }

        except (OSError, ValueError, IndexError):
            pass

        return {
            "memory_total_bytes": 0,
            "memory_available_bytes": 0,
            "memory_percent": 0.0,
        }

    def _cpu_percent(self):
        try:
            import psutil

            return float(psutil.cpu_percent(interval=0.2))

        except ImportError:
            return 0.0

        except Exception:
            log.exception("Unable to read CPU usage")
            return 0.0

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

    def _capacity(self, memory_available, disk_free, cpu_count):
        """Estimate total capacity using host resources.

        Memory and disk estimates include a fixed host reserve so the
        agent and operating system are not treated as disposable capacity.
        """
        memory_per_terminal = self.memory_per_terminal_mb * MIB
        disk_per_terminal = self.disk_per_terminal_mb * MIB

        memory_reserve = 2 * GIB
        disk_reserve = 5 * GIB

        if memory_available <= 0 or disk_free <= 0:
            return 1

        usable_memory = max(
            0,
            memory_available - memory_reserve,
        )

        usable_disk = max(
            0,
            disk_free - disk_reserve,
        )

        memory_capacity = (
            usable_memory // memory_per_terminal
        )

        disk_capacity = (
            usable_disk // disk_per_terminal
        )

        cpu_capacity = cpu_count * self.terminals_per_cpu

        estimate = min(
            memory_capacity,
            disk_capacity,
            cpu_capacity,
            MAX_RECOMMENDED_CAPACITY,
        )

        # The existing API requires a value from 1 to 1000.
        # A capacity of 1 does not mean one free slot: the API subtracts
        # existing assignments before assigning additional accounts.
        return max(1, int(estimate))

    def sample(self):
        cpu_count = self.cpu_count()
        memory = self._memory_metrics()

        disk = _safe_disk_usage(self.workspace)

        if disk is None:
            disk = _safe_disk_usage("/")

        disk_free = int(disk.free) if disk else 0

        memory_available = int(
            memory["memory_available_bytes"]
        )

        capacity = self._capacity(
            memory_available,
            disk_free,
            cpu_count,
        )

        metrics = {
            "cpu_count": cpu_count,
            "cpu_percent": self._cpu_percent(),
            "memory_total_bytes": int(
                memory["memory_total_bytes"]
            ),
            "memory_available_bytes": memory_available,
            "memory_percent": float(
                memory["memory_percent"]
            ),
            "process_count": self._process_count(),
            "disk_free_bytes": disk_free,
            "recommended_capacity": capacity,
        }

        terminal_count = _count_mt5_terminals()

        if terminal_count is not None:
            metrics["mt5_terminal_processes"] = terminal_count

        return metrics

    def account_capacity(self, configured_limit):
        try:
            limit = int(configured_limit)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("invalid_configured_capacity")

        if limit < 1:
            raise ValueError("configured_capacity_must_be_positive")

        return min(limit, MAX_RECOMMENDED_CAPACITY)
