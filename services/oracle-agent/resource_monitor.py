"""Oracle host resource monitoring and conservative MT5 capacity estimates.

recommended_capacity is the estimated TOTAL number of MT5 account terminals
this host can safely support. The API subtracts accounts already assigned to
the agent, so this value must be based on host capacity, not free RAM alone.

The estimate is deliberately conservative. It uses physical memory and total
workspace disk capacity for the long-term limit, then applies live pressure
guards so a heavily loaded host receives no new assignments. A zero value is
valid and means do not assign additional accounts; existing accounts remain
assigned and are not stopped by this monitor.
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
HOST_MEMORY_RESERVE_GIB = 2
HOST_DISK_RESERVE_GIB = 5
CPU_PRESSURE_LIMIT_PERCENT = 95.0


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
    """Count visible MT5 terminal processes when psutil is available."""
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
                command = " ".join(process.info.get("cmdline") or []).lower()
                combined = " ".join((name, executable, command))
                if "terminal64.exe" in combined or "terminal.exe" in combined:
                    count += 1
            except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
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
            if memory_per_terminal_mb is not None
            else _positive_env_int(
                "MT5_MEMORY_PER_TERMINAL_MB",
                DEFAULT_MEMORY_PER_TERMINAL_MB,
                minimum=256,
            )
        )
        self.disk_per_terminal_mb = (
            disk_per_terminal_mb
            if disk_per_terminal_mb is not None
            else _positive_env_int(
                "MT5_DISK_PER_TERMINAL_MB",
                DEFAULT_DISK_PER_TERMINAL_MB,
                minimum=256,
            )
        )
        self.terminals_per_cpu = (
            terminals_per_cpu
            if terminals_per_cpu is not None
            else _positive_env_int(
                "MT5_TERMINALS_PER_CPU",
                DEFAULT_TERMINALS_PER_CPU,
                minimum=1,
                maximum=32,
            )
        )
        if self.memory_per_terminal_mb < 256:
            raise ValueError("memory_per_terminal_mb_too_small")
        if self.disk_per_terminal_mb < 256:
            raise ValueError("disk_per_terminal_mb_too_small")
        if self.terminals_per_cpu < 1:
            raise ValueError("terminals_per_cpu_must_be_positive")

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
                    "memory_percent": round((used / total) * 100, 2),
                }
        except (OSError, ValueError, IndexError):
            pass

        # Unknown memory is not treated as unlimited capacity.
        return {
            "memory_total_bytes": 0,
            "memory_available_bytes": 0,
            "memory_percent": 100.0,
        }

    def _cpu_percent(self):
        try:
            import psutil
            return float(psutil.cpu_percent(interval=0.2))
        except ImportError:
            return 0.0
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
            return sum(1 for entry in os.listdir("/proc") if entry.isdigit())
        except OSError:
            return 0

    def _capacity(
        self,
        memory_total,
        disk_total,
        cpu_count,
        memory_available=None,
        disk_free=None,
        cpu_percent=0.0,
    ):
        """Return total sustainable terminal count, or zero under pressure."""
        if memory_total <= 0 or disk_total <= 0:
            return 0

        # Stop new allocation during acute host pressure. This does not stop
        # or detach already-assigned accounts.
        if memory_available is not None and memory_available < self.memory_per_terminal_mb * MIB:
            return 0
        if disk_free is not None and disk_free < self.disk_per_terminal_mb * MIB:
            return 0
        if cpu_percent >= CPU_PRESSURE_LIMIT_PERCENT:
            return 0

        usable_memory = max(0, memory_total - HOST_MEMORY_RESERVE_GIB * GIB)
        usable_disk = max(0, disk_total - HOST_DISK_RESERVE_GIB * GIB)
        memory_capacity = usable_memory // (self.memory_per_terminal_mb * MIB)
        disk_capacity = usable_disk // (self.disk_per_terminal_mb * MIB)
        cpu_capacity = max(0, cpu_count) * self.terminals_per_cpu

        return max(0, min(
            int(memory_capacity),
            int(disk_capacity),
            int(cpu_capacity),
            MAX_RECOMMENDED_CAPACITY,
        ))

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
        try:
            limit = int(configured_limit)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("invalid_configured_capacity")
        if limit < 1:
            raise ValueError("configured_capacity_must_be_positive")
        return min(limit, MAX_RECOMMENDED_CAPACITY)
