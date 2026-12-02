
"""
GOLD SCALPER AI
File: services/oracle-agent/worker_registry.py

Thread-safe in-memory worker registry.

Important:
    - One registered worker per account.
    - Account assignments remain durable in the API database.
    - This registry is only an in-memory runtime registry.
    - Removing a registry entry does not stop its process.
"""

from __future__ import annotations

import threading
import logging

log = logging.getLogger("gold-agent.worker-registry")


class WorkerRegistry:
    def __init__(self):
        self._lock = threading.RLock()
        self._workers = {}

    # --------------------------------------------------------
    # VALIDATION
    # --------------------------------------------------------

    @staticmethod
    def _account_key(account_id):
        if account_id is None:
            raise ValueError("account_id is required")

        key = str(account_id).strip()

        if not key:
            raise ValueError("account_id cannot be blank")

        return key

    # --------------------------------------------------------
    # REGISTER WORKER
    # --------------------------------------------------------

    def register(self, account_id, worker):
        key = self._account_key(account_id)

        if worker is None:
            raise ValueError("worker is required")

        with self._lock:
            if key in self._workers:
                raise RuntimeError(
                    "account_worker_already_registered"
                )

            self._workers[key] = worker

            log.info(
                "Worker registered for account %s",
                key,
            )

            return worker

    # --------------------------------------------------------
    # GET WORKER
    # --------------------------------------------------------

    def get(self, account_id):
        key = self._account_key(account_id)

        with self._lock:
            return self._workers.get(key)

    # --------------------------------------------------------
    # REMOVE WORKER
    # --------------------------------------------------------

    def remove(self, account_id):
        key = self._account_key(account_id)

        with self._lock:
            worker = self._workers.pop(key, None)

            if worker is not None:
                log.info(
                    "Worker unregistered for account %s",
                    key,
                )

            return worker

    # --------------------------------------------------------
    # REGISTRY SNAPSHOT
    # --------------------------------------------------------

    def snapshot(self):
        with self._lock:
            return list(self._workers.keys())

    # --------------------------------------------------------
    # REGISTRY INFORMATION
    # --------------------------------------------------------

    def count(self):
        with self._lock:
            return len(self._workers)

    def contains(self, account_id):
        key = self._account_key(account_id)

        with self._lock:
            return key in self._workers

    def clear(self):
        """
        Clear registry references only.

        Does not stop processes or delete durable API assignments.
        """
        with self._lock:
            account_ids = list(self._workers.keys())
            self._workers.clear()

            log.info(
                "Cleared %s worker registry entries",
                len(account_ids),
            )

            return account_ids
