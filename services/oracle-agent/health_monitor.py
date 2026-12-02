
"""Host health checks that feed capacity reporting without exposing secrets."""

import logging
import math
import shutil

from resource_monitor import ResourceMonitor

log = logging.getLogger(__name__)

GIB = 1024 ** 3


class HealthMonitor:
    def __init__(self, resource_monitor=None):
        self.resources = resource_monitor or ResourceMonitor()

    @staticmethod
    def _number(value, default=0):
        if isinstance(value, bool):
            return float(default)

        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return float(default)

        if not math.isfinite(number):
            return float(default)

        return number

    def check(self):
        try:
            sampled = self.resources.sample()
        except Exception:
            log.exception("Execution host resource sampling failed")
            sampled = {}

        if not isinstance(sampled, dict):
            log.error("Resource monitor returned invalid metrics")
            sampled = {}

        # Copy the source so callers do not receive a mutable reference
        # owned by the resource monitor.
        metrics = dict(sampled)

        try:
            fallback_disk_free = shutil.disk_usage("/").free
        except OSError:
            log.exception("Unable to read host disk usage")
            fallback_disk_free = 0

        disk_free = self._number(
            metrics.get("disk_free_bytes", fallback_disk_free),
            fallback_disk_free,
        )

        memory_percent = self._number(
            metrics.get("memory_percent", 0)
        )

        cpu_percent = self._number(
            metrics.get("cpu_percent", 0)
        )

        # Normalize invalid or out-of-range percentages.
        memory_percent = min(max(memory_percent, 0), 100)
        cpu_percent = min(max(cpu_percent, 0), 100)
        disk_free = max(disk_free, 0)

        metrics["disk_free_bytes"] = int(disk_free)
        metrics["memory_percent"] = memory_percent
        metrics["cpu_percent"] = cpu_percent

        if disk_free < 2 * GIB:
            log.warning("Low free disk space on execution host")

        if memory_percent > 90:
            log.warning("High memory pressure on execution host")

        if cpu_percent > 95:
            log.warning("High CPU usage on execution host")

        return metrics
