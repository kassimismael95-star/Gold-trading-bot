
"""Host resource sampling and conservative MT5 worker capacity estimates."""

import os
import shutil

try:
    import psutil
except ImportError:
    psutil = None


GIB = 1024 ** 3
MIN_FREE_DISK_BYTES = 2 * GIB
MEMORY_PER_TERMINAL_BYTES = int(1.5 * GIB)
DISK_PER_TERMINAL_BYTES = int(0.5 * GIB)
MAX_RECOMMENDED_CAPACITY = 1000


class ResourceMonitor:
    def sample(self):
        """Return host metrics and a conservative terminal capacity estimate."""
        cpu_count = os.cpu_count() or 1

        try:
            disk_free = int(shutil.disk_usage("/").free)
        except (OSError, ValueError):
            disk_free = 0

        result = {
            "cpu_count": cpu_count,
            "disk_free_bytes": max(0, disk_free),
        }

        if psutil is None:
            result.update({
                "cpu_percent": 0.0,
                "memory_total_bytes": 0,
                "memory_available_bytes": 0,
                "memory_percent": 0.0,
                "process_count": 0,
                "recommended_capacity": 1,
            })
            return result

        try:
            memory = psutil.virtual_memory()
            cpu_percent = float(psutil.cpu_percent(interval=0.2))
            process_count = len(psutil.pids())

            memory_total = int(memory.total)
            memory_available = int(memory.available)
            memory_percent = float(memory.percent)

            result.update({
                "cpu_percent": cpu_percent,
                "memory_total_bytes": memory_total,
                "memory_available_bytes": memory_available,
                "memory_percent": memory_percent,
                "process_count": process_count,
            })

            # Keep at least 1 GiB free for the operating system and services.
            usable_memory = max(0, memory_available - GIB)

            memory_capacity = (
                usable_memory // MEMORY_PER_TERMINAL_BYTES
            )

            cpu_capacity = max(1, cpu_count * 4)

            usable_disk = max(
                0,
                disk_free - MIN_FREE_DISK_BYTES,
            )

            disk_capacity = (
                usable_disk // DISK_PER_TERMINAL_BYTES
            )

            capacity = min(
                memory_capacity,
                cpu_capacity,
                disk_capacity,
                MAX_RECOMMENDED_CAPACITY,
            )

            # The API currently requires recommended_capacity >= 1.
            # One is a conservative minimum report, not a guarantee that
            # a new terminal can safely be launched.
            result["recommended_capacity"] = max(
                1,
                int(capacity),
            )

        except (OSError, RuntimeError, ValueError):
            result.update({
                "cpu_percent": 100.0,
                "memory_total_bytes": 0,
                "memory_available_bytes": 0,
                "memory_percent": 100.0,
                "process_count": 0,
                "recommended_capacity": 1,
            })

        return result

    def cpu_count(self):
        return os.cpu_count() or 1

    def account_capacity(self, configured_limit):
        """Validate an administrator-configured account capacity."""
        if isinstance(configured_limit, bool):
            raise ValueError("invalid_configured_capacity")

        try:
            limit = int(configured_limit)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("invalid_configured_capacity") from exc

        if limit < 0:
            raise ValueError("invalid_configured_capacity")

        return min(limit, MAX_RECOMMENDED_CAPACITY)
