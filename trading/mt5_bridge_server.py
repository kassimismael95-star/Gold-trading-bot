
"""
GOLD SCALPER AI
File: trading/mt5_bridge_server.py

Secure MT5 HTTP bridge.

Responsibilities:
- Authenticated command submission.
- Account-isolated command polling.
- Atomic command claiming.
- Lease-token command acknowledgement.
- Expired lease recovery.
- SQLite persistence.
- Broker account, position and price snapshots.
- Snapshot freshness validation.

This bridge does not generate trading signals, approve entries,
change the original MQL5 entry strategy, or independently trade.

Environment variables:
    MT5_BRIDGE_HOST
    MT5_BRIDGE_PORT
    MT5_BRIDGE_API_KEY
    MT5_BRIDGE_DB
    MT5_COMMAND_LEASE_SECONDS
    MT5_BRIDGE_MAX_REQUEST_BYTES
    MT5_BRIDGE_SNAPSHOT_MAX_AGE
    MT5_BRIDGE_ACCOUNT_KEYS

Example account keys:
    MT5_BRIDGE_ACCOUNT_KEYS={"account-001":"a-long-secret-value"}

Account-specific endpoints use:
    X-Account-ID
    X-Account-Key

Controller endpoints use:
    Authorization: Bearer <MT5_BRIDGE_API_KEY>
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import time
import uuid

from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator, Optional
from urllib.parse import parse_qs, unquote, urlparse


# ============================================================
# CONFIGURATION
# ============================================================

HOST = os.getenv("MT5_BRIDGE_HOST", "127.0.0.1").strip()
PORT = int(os.getenv("MT5_BRIDGE_PORT", "8080"))

API_KEY = os.getenv("MT5_BRIDGE_API_KEY", "").strip()

DATABASE_PATH = Path(
    os.getenv("MT5_BRIDGE_DB", "data/mt5_bridge.db")
)

COMMAND_LEASE_SECONDS = int(
    os.getenv("MT5_COMMAND_LEASE_SECONDS", "60")
)

MAX_REQUEST_BYTES = int(
    os.getenv(
        "MT5_BRIDGE_MAX_REQUEST_BYTES",
        str(2 * 1024 * 1024),
    )
)

SNAPSHOT_MAX_AGE_SECONDS = int(
    os.getenv("MT5_BRIDGE_SNAPSHOT_MAX_AGE", "30")
)

LOG_LEVEL = os.getenv(
    "MT5_BRIDGE_LOG_LEVEL",
    "INFO",
).upper()

ACCOUNT_KEYS_RAW = os.getenv(
    "MT5_BRIDGE_ACCOUNT_KEYS",
    "",
).strip()

ACCOUNT_ID_PATTERN = re.compile(
    r"^[A-Za-z0-9_.:@-]{1,256}$"
)

COMMAND_TERMINAL_STATUSES = {
    "complete",
    "failed",
    "rejected",
    "cancelled",
}


# ============================================================
# LOGGING
# ============================================================

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s %(levelname)s %(message)s",
)

logger = logging.getLogger("gold_mt5_bridge")


# ============================================================
# STARTUP VALIDATION
# ============================================================

if not API_KEY:
    raise RuntimeError(
        "MT5_BRIDGE_API_KEY is required."
    )

if len(API_KEY) < 24:
    raise RuntimeError(
        "MT5_BRIDGE_API_KEY must contain at least 24 characters."
    )

if not 1 <= PORT <= 65535:
    raise RuntimeError("MT5_BRIDGE_PORT is invalid.")

if COMMAND_LEASE_SECONDS < 10:
    raise RuntimeError(
        "MT5_COMMAND_LEASE_SECONDS must be at least 10."
    )

if MAX_REQUEST_BYTES < 1024:
    raise RuntimeError(
        "MT5_BRIDGE_MAX_REQUEST_BYTES must be at least 1024."
    )

if SNAPSHOT_MAX_AGE_SECONDS < 1:
    raise RuntimeError(
        "MT5_BRIDGE_SNAPSHOT_MAX_AGE must be positive."
    )

try:
    ACCOUNT_KEYS = (
        json.loads(ACCOUNT_KEYS_RAW)
        if ACCOUNT_KEYS_RAW
        else {}
    )
except json.JSONDecodeError as exc:
    raise RuntimeError(
        "MT5_BRIDGE_ACCOUNT_KEYS must be valid JSON."
    ) from exc

if not isinstance(ACCOUNT_KEYS, dict):
    raise RuntimeError(
        "MT5_BRIDGE_ACCOUNT_KEYS must be a JSON object."
    )

for account_id, account_key in ACCOUNT_KEYS.items():
    if (
        not isinstance(account_id, str)
        or not ACCOUNT_ID_PATTERN.fullmatch(account_id)
        or not isinstance(account_key, str)
        or len(account_key) < 24
    ):
        raise RuntimeError(
            "Every account key must have a valid account ID "
            "and a secret of at least 24 characters."
        )

DATABASE_PATH.parent.mkdir(
    parents=True,
    exist_ok=True,
)

if not ACCOUNT_KEYS:
    logger.warning(
        "No account-specific keys configured. "
        "Account endpoints will use the global API key. "
        "Configure MT5_BRIDGE_ACCOUNT_KEYS for stronger isolation."
    )


# ============================================================
# SQLITE CONNECTION MANAGER
# ============================================================

@contextmanager
def get_connection() -> Iterator[sqlite3.Connection]:
    """
    Opens and reliably closes a SQLite connection.

    Every database operation uses this context manager so
    connections are not left open after successful operations
    or exceptions.
    """

    connection = sqlite3.connect(
        str(DATABASE_PATH),
        timeout=30,
        isolation_level=None,
    )

    connection.row_factory = sqlite3.Row

    try:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=30000")

        yield connection

    finally:
        connection.close()


# ============================================================
# DATABASE INITIALIZATION
# ============================================================

def table_columns(
    db: sqlite3.Connection,
    table: str,
) -> set[str]:
    rows = db.execute(
        f"PRAGMA table_info({table})"
    ).fetchall()

    return {
        row["name"]
        for row in rows
    }


def initialize_database() -> None:
    with get_connection() as db:
        db.execute("PRAGMA journal_mode=WAL")

        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS bridge_commands (
                command_id TEXT PRIMARY KEY,
                account_id TEXT NOT NULL,
                command_json TEXT NOT NULL,
                status TEXT NOT NULL,
                result_json TEXT,
                error TEXT,
                created_at REAL NOT NULL,
                claimed_at REAL,
                completed_at REAL
            );

            CREATE INDEX IF NOT EXISTS idx_bridge_commands_queue
            ON bridge_commands(account_id, status, created_at);

            CREATE TABLE IF NOT EXISTS bridge_account_state (
                account_id TEXT PRIMARY KEY,
                account_json TEXT NOT NULL,
                positions_json TEXT NOT NULL,
                prices_json TEXT NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS bridge_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                event_json TEXT NOT NULL,
                created_at REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_bridge_events_account
            ON bridge_events(account_id, created_at);
            """
        )

        # Additive migration for databases created by the
        # previous bridge implementation.
        columns = table_columns(
            db,
            "bridge_commands",
        )

        migrations = {
            "lease_token": "TEXT",
            "attempts": "INTEGER NOT NULL DEFAULT 0",
        }

        for column, definition in migrations.items():
            if column not in columns:
                db.execute(
                    f"ALTER TABLE bridge_commands "
                    f"ADD COLUMN {column} {definition}"
                )

    logger.info(
        "Bridge database initialized: %s",
        DATABASE_PATH,
    )


# ============================================================
# COMMON HELPERS
# ============================================================

def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def json_safe(value: Any) -> str:
    return json.dumps(
        value,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def json_response(
    handler: BaseHTTPRequestHandler,
    status_code: int,
    payload: dict[str, Any],
) -> None:
    body = json_safe(payload).encode("utf-8")

    handler.send_response(status_code)

    handler.send_header(
        "Content-Type",
        "application/json; charset=utf-8",
    )

    handler.send_header(
        "Content-Length",
        str(len(body)),
    )

    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.end_headers()

    try:
        handler.wfile.write(body)
    except (BrokenPipeError, ConnectionResetError):
        logger.warning(
            "Client disconnected before response completed."
        )


def read_json_body(
    handler: BaseHTTPRequestHandler,
) -> dict[str, Any]:

    transfer_encoding = handler.headers.get(
        "Transfer-Encoding",
        "",
    ).lower()

    if transfer_encoding:
        raise ValueError(
            "Transfer-Encoding is not supported."
        )

    raw_length = handler.headers.get(
        "Content-Length",
        "",
    )

    if not raw_length:
        return {}

    try:
        length = int(raw_length)
    except (TypeError, ValueError):
        raise ValueError("Invalid Content-Length.")

    if length < 0 or length > MAX_REQUEST_BYTES:
        raise ValueError(
            "Request body is too large or invalid."
        )

    content_type = handler.headers.get(
        "Content-Type",
        "",
    ).lower()

    if "application/json" not in content_type:
        raise ValueError(
            "Content-Type must be application/json."
        )

    raw = handler.rfile.read(length)

    if len(raw) != length:
        raise ValueError("Incomplete request body.")

    if not raw:
        return {}

    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError(
            "Request body must contain valid JSON."
        )

    if not isinstance(payload, dict):
        raise ValueError(
            "JSON request body must be an object."
        )

    return payload


def valid_identifier(value: Any) -> bool:
    return (
        isinstance(value, str)
        and bool(ACCOUNT_ID_PATTERN.fullmatch(value.strip()))
    )


def normalize_account_id(value: Any) -> str:
    if not valid_identifier(value):
        raise ValueError(
            "A valid account_id is required."
        )

    return value.strip()


def get_query_value(
    query: dict[str, list[str]],
    name: str,
) -> Optional[str]:

    values = query.get(name, [])

    if not values:
        return None

    value = values[0]

    if not isinstance(value, str):
        return None

    return value.strip()


def parse_json_or_default(
    value: Optional[str],
    default: Any,
) -> Any:

    if value is None:
        return default

    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


def validate_json_size(value: Any) -> None:
    try:
        encoded = json_safe(value).encode("utf-8")
    except (TypeError, ValueError):
        raise ValueError(
            "Payload contains unsupported or non-finite JSON values."
        )

    if len(encoded) > MAX_REQUEST_BYTES:
        raise ValueError("Payload is too large.")


# ============================================================
# AUTHENTICATION
# ============================================================

def constant_time_match(
    supplied: str,
    expected: str,
) -> bool:

    return hmac.compare_digest(
        supplied.encode("utf-8"),
        expected.encode("utf-8"),
    )


def authenticate_global(
    handler: BaseHTTPRequestHandler,
) -> bool:

    authorization = handler.headers.get(
        "Authorization",
        "",
    )

    prefix = "Bearer "

    if not authorization.startswith(prefix):
        return False

    supplied = authorization[len(prefix):].strip()

    if not supplied:
        return False

    return constant_time_match(
        supplied,
        API_KEY,
    )


def authenticate_account(
    handler: BaseHTTPRequestHandler,
    account_id: str,
) -> bool:

    header_account = handler.headers.get(
        "X-Account-ID",
        "",
    ).strip()

    if header_account != account_id:
        return False

    if ACCOUNT_KEYS:
        expected = ACCOUNT_KEYS.get(account_id)

        if not expected:
            return False

        supplied = handler.headers.get(
            "X-Account-Key",
            "",
        ).strip()

        if not supplied:
            return False

        return constant_time_match(
            supplied,
            expected,
        )

    # Backward-compatible mode.
    return authenticate_global(handler)


# ============================================================
# COMMAND QUEUE
# ============================================================

def submit_command(
    account_id: str,
    command: dict[str, Any],
) -> str:

    account_id = normalize_account_id(account_id)

    if not isinstance(command, dict):
        raise ValueError(
            "command must be a JSON object."
        )

    validate_json_size(command)

    command_id = str(uuid.uuid4())
    now = time.time()

    command_record = dict(command)
    command_record["account_id"] = account_id

    with get_connection() as db:
        db.execute(
            """
            INSERT INTO bridge_commands (
                command_id,
                account_id,
                command_json,
                status,
                created_at,
                attempts
            )
            VALUES (?, ?, ?, 'queued', ?, 0)
            """,
            (
                command_id,
                account_id,
                json_safe(command_record),
                now,
            ),
        )

    logger.info(
        "Command queued: id=%s account=%s",
        command_id,
        account_id,
    )

    return command_id


def claim_next_command(
    account_id: str,
) -> Optional[dict[str, Any]]:

    account_id = normalize_account_id(account_id)

    now = time.time()
    expired_before = now - COMMAND_LEASE_SECONDS

    with get_connection() as db:
        db.execute("BEGIN IMMEDIATE")

        try:
            # Recover expired claims for this account only.
            db.execute(
                """
                UPDATE bridge_commands
                SET status = 'queued',
                    claimed_at = NULL,
                    lease_token = NULL
                WHERE account_id = ?
                  AND status = 'processing'
                  AND claimed_at IS NOT NULL
                  AND claimed_at < ?
                """,
                (
                    account_id,
                    expired_before,
                ),
            )

            row = db.execute(
                """
                SELECT command_id, command_json
                FROM bridge_commands
                WHERE account_id = ?
                  AND status = 'queued'
                ORDER BY created_at ASC
                LIMIT 1
                """,
                (account_id,),
            ).fetchone()

            if row is None:
                db.execute("COMMIT")
                return None

            command_id = row["command_id"]
            lease_token = secrets.token_urlsafe(32)

            updated = db.execute(
                """
                UPDATE bridge_commands
                SET status = 'processing',
                    claimed_at = ?,
                    lease_token = ?,
                    attempts = attempts + 1
                WHERE command_id = ?
                  AND account_id = ?
                  AND status = 'queued'
                """,
                (
                    now,
                    lease_token,
                    command_id,
                    account_id,
                ),
            )

            if updated.rowcount != 1:
                db.execute("ROLLBACK")
                return None

            db.execute("COMMIT")

            command = parse_json_or_default(
                row["command_json"],
                {},
            )

            return {
                "command_id": command_id,
                "account_id": account_id,
                "lease_token": lease_token,
                "lease_expires_at": (
                    now + COMMAND_LEASE_SECONDS
                ),
                "command": command,
            }

        except Exception:
            db.execute("ROLLBACK")
            raise


def record_command_result(
    command_id: str,
    account_id: str,
    lease_token: str,
    payload: dict[str, Any],
) -> bool:

    if not isinstance(command_id, str) or not command_id:
        raise ValueError("Invalid command_id.")

    account_id = normalize_account_id(account_id)

    if (
        not isinstance(lease_token, str)
        or len(lease_token) < 20
    ):
        raise ValueError(
            "A valid lease_token is required."
        )

    if not isinstance(payload, dict):
        raise ValueError(
            "Result must be a JSON object."
        )

    success = payload.get("success")

    if not isinstance(success, bool):
        raise ValueError(
            "Command result must include boolean success."
        )

    validate_json_size(payload)

    result_json = json_safe(payload)
    now = time.time()

    status = "complete" if success else "failed"

    error = None

    if not success:
        error = str(
            payload.get("error")
            or payload.get("message")
            or "MT5 command failed"
        )[:2000]

    with get_connection() as db:
        db.execute("BEGIN IMMEDIATE")

        try:
            row = db.execute(
                """
                SELECT
                    account_id,
                    status,
                    lease_token,
                    claimed_at,
                    result_json
                FROM bridge_commands
                WHERE command_id = ?
                """,
                (command_id,),
            ).fetchone()

            if row is None:
                db.execute("ROLLBACK")
                return False

            if row["account_id"] != account_id:
                db.execute("ROLLBACK")
                return False

            if row["status"] in COMMAND_TERMINAL_STATUSES:
                same_result = (
                    row["result_json"] == result_json
                )

                db.execute("COMMIT")
                return same_result

            if row["status"] != "processing":
                db.execute("ROLLBACK")
                return False

            if not row["lease_token"]:
                db.execute("ROLLBACK")
                return False

            if not constant_time_match(
                lease_token,
                row["lease_token"],
            ):
                db.execute("ROLLBACK")
                return False

            if (
                row["claimed_at"] is None
                or row["claimed_at"] < (
                    now - COMMAND_LEASE_SECONDS
                )
            ):
                db.execute("ROLLBACK")
                return False

            db.execute(
                """
                UPDATE bridge_commands
                SET status = ?,
                    result_json = ?,
                    error = ?,
                    completed_at = ?,
                    lease_token = NULL
                WHERE command_id = ?
                """,
                (
                    status,
                    result_json,
                    error,
                    now,
                    command_id,
                ),
            )

            db.execute("COMMIT")

        except Exception:
            db.execute("ROLLBACK")
            raise

    logger.info(
        "Command result recorded: id=%s status=%s",
        command_id,
        status,
    )

    return True


def get_command(
    command_id: str,
    account_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:

    with get_connection() as db:
        if account_id:
            row = db.execute(
                """
                SELECT
                    command_id,
                    account_id,
                    status,
                    result_json,
                    error,
                    created_at,
                    claimed_at,
                    completed_at,
                    attempts
                FROM bridge_commands
                WHERE command_id = ?
                  AND account_id = ?
                """,
                (
                    command_id,
                    account_id,
                ),
            ).fetchone()
        else:
            row = db.execute(
                """
                SELECT
                    command_id,
                    account_id,
                    status,
                    result_json,
                    error,
                    created_at,
                    claimed_at,
                    completed_at,
                    attempts
                FROM bridge_commands
                WHERE command_id = ?
                """,
                (command_id,),
            ).fetchone()

    if row is None:
        return None

    result = parse_json_or_default(
        row["result_json"],
        None,
    )

    return {
        "command_id": row["command_id"],
        "account_id": row["account_id"],
        "status": row["status"],
        "success": (
            result.get("success")
            if isinstance(result, dict)
            else None
        ),
        "result": result,
        "error": row["error"],
        "created_at": row["created_at"],
        "claimed_at": row["claimed_at"],
        "completed_at": row["completed_at"],
        "attempts": row["attempts"],
    }


# ============================================================
# BROKER SNAPSHOT STORAGE
# ============================================================

def save_account_state(
    account_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:

    account_id = normalize_account_id(account_id)

    account = payload.get("account", {})
    positions = payload.get("positions", [])
    prices = payload.get("prices", {})

    if not isinstance(account, dict):
        raise ValueError(
            "account must be an object."
        )

    if not isinstance(positions, list):
        raise ValueError(
            "positions must be an array."
        )

    if not isinstance(prices, dict):
        raise ValueError(
            "prices must be an object."
        )

    validate_json_size({
        "account": account,
        "positions": positions,
        "prices": prices,
    })

    now = time.time()

    with get_connection() as db:
        db.execute(
            """
            INSERT INTO bridge_account_state (
                account_id,
                account_json,
                positions_json,
                prices_json,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(account_id)
            DO UPDATE SET
                account_json = excluded.account_json,
                positions_json = excluded.positions_json,
                prices_json = excluded.prices_json,
                updated_at = excluded.updated_at
            """,
            (
                account_id,
                json_safe(account),
                json_safe(positions),
                json_safe(prices),
                now,
            ),
        )

        db.execute(
            """
            INSERT INTO bridge_events (
                account_id,
                event_type,
                event_json,
                created_at
            )
            VALUES (?, 'snapshot_updated', ?, ?)
            """,
            (
                account_id,
                json_safe({
                    "position_count": len(positions),
                    "price_count": len(prices),
                }),
                now,
            ),
        )

    return {
        "account_id": account_id,
        "updated_at": now,
    }


def get_account_state(
    account_id: str,
) -> Optional[dict[str, Any]]:

    if not valid_identifier(account_id):
        return None

    with get_connection() as db:
        row = db.execute(
            """
            SELECT
                account_json,
                positions_json,
                prices_json,
                updated_at
            FROM bridge_account_state
            WHERE account_id = ?
            """,
            (account_id,),
        ).fetchone()

    if row is None:
        return None

    age = max(
        0.0,
        time.time() - row["updated_at"],
    )

    return {
        "account": parse_json_or_default(
            row["account_json"],
            {},
        ),
        "positions": parse_json_or_default(
            row["positions_json"],
            [],
        ),
        "prices": parse_json_or_default(
            row["prices_json"],
            {},
        ),
        "updated_at": row["updated_at"],
        "age_seconds": age,
        "stale": (
            age > SNAPSHOT_MAX_AGE_SECONDS
        ),
    }


def require_fresh_state(
    account_id: str,
) -> tuple[
    Optional[dict[str, Any]],
    Optional[str],
]:

    state = get_account_state(account_id)

    if state is None:
        return None, "No broker snapshot received yet."

    if state["stale"]:
        return None, "Broker snapshot is stale."

    return state, None


# ============================================================
# HTTP HANDLER
# ============================================================

class MT5BridgeHandler(BaseHTTPRequestHandler):

    server_version = "GoldScalperBridge/2.1"

    def log_message(
        self,
        format_string: str,
        *args: Any,
    ) -> None:

        logger.info(
            "%s - %s",
            self.address_string(),
            format_string % args,
        )

    def require_global_auth(self) -> bool:

        if authenticate_global(self):
            return True

        json_response(
            self,
            401,
            {
                "success": False,
                "error": "Unauthorized",
            },
        )

        return False

    def require_account_auth(
        self,
        account_id: str,
    ) -> bool:

        if authenticate_account(
            self,
            account_id,
        ):
            return True

        json_response(
            self,
            401,
            {
                "success": False,
                "error": "Account authentication failed",
            },
        )

        return False

    def send_not_found(self) -> None:

        json_response(
            self,
            404,
            {
                "success": False,
                "error": "Endpoint not found",
            },
        )

    # ========================================================
    # GET
    # ========================================================

    def do_GET(self) -> None:

        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)

        try:
            # ------------------------------------------------
            # HEALTH
            # ------------------------------------------------

            if path == "/health":

                if not self.require_global_auth():
                    return

                json_response(
                    self,
                    200,
                    {
                        "success": True,
                        "status": "ok",
                        "service": "gold-mt5-bridge",
                        "time": utc_timestamp(),
                    },
                )

                return

            # ------------------------------------------------
            # COMMAND POLLING
            # ------------------------------------------------

            if path == "/commands/next":

                account_id = get_query_value(
                    query,
                    "account_id",
                )

                if not valid_identifier(account_id):
                    json_response(
                        self,
                        400,
                        {
                            "success": False,
                            "error": "account_id is required",
                        },
                    )
                    return

                account_id = account_id.strip()

                if not self.require_account_auth(account_id):
                    return

                command = claim_next_command(account_id)

                if command is None:
                    json_response(
                        self,
                        200,
                        {
                            "command_id": None,
                            "command": None,
                        },
                    )
                    return

                json_response(
                    self,
                    200,
                    command,
                )

                return

            # ------------------------------------------------
            # COMMAND STATUS
            # ------------------------------------------------

            if path.startswith("/commands/"):

                parts = path.strip("/").split("/")

                if len(parts) != 2:
                    self.send_not_found()
                    return

                command_id = unquote(parts[1])

                if not command_id or len(command_id) > 128:
                    json_response(
                        self,
                        400,
                        {
                            "success": False,
                            "error": "Invalid command ID",
                        },
                    )
                    return

                if not self.require_global_auth():
                    return

                result = get_command(command_id)

                if result is None:
                    json_response(
                        self,
                        404,
                        {
                            "success": False,
                            "error": "Command not found",
                        },
                    )
                    return

                json_response(
                    self,
                    200,
                    result,
                )

                return

            # ------------------------------------------------
            # BROKER SNAPSHOTS
            # ------------------------------------------------

            if path in {
                "/positions",
                "/account",
                "/price",
            }:

                account_id = get_query_value(
                    query,
                    "account_id",
                )

                if not valid_identifier(account_id):
                    json_response(
                        self,
                        400,
                        {
                            "success": False,
                            "error": "account_id is required",
                        },
                    )
                    return

                account_id = account_id.strip()

                if not self.require_account_auth(account_id):
                    return

                state, error = require_fresh_state(account_id)

                if state is None:
                    json_response(
                        self,
                        503,
                        {
                            "success": False,
                            "error": error,
                        },
                    )
                    return

                if path == "/positions":

                    json_response(
                        self,
                        200,
                        {
                            "success": True,
                            "account_id": account_id,
                            "positions": state["positions"],
                            "updated_at": state["updated_at"],
                            "age_seconds": state["age_seconds"],
                        },
                    )

                    return

                if path == "/account":

                    json_response(
                        self,
                        200,
                        {
                            "success": True,
                            "account_id": account_id,
                            "account": state["account"],
                            "updated_at": state["updated_at"],
                            "age_seconds": state["age_seconds"],
                        },
                    )

                    return

                symbol = get_query_value(
                    query,
                    "symbol",
                )

                if not symbol:
                    json_response(
                        self,
                        400,
                        {
                            "success": False,
                            "error": "symbol is required",
                        },
                    )
                    return

                price = state["prices"].get(symbol)

                if price is None:
                    json_response(
                        self,
                        404,
                        {
                            "success": False,
                            "error": "Symbol price not available",
                            "symbol": symbol,
                        },
                    )
                    return

                json_response(
                    self,
                    200,
                    {
                        "success": True,
                        "account_id": account_id,
                        "symbol": symbol,
                        "price": price,
                        "updated_at": state["updated_at"],
                        "age_seconds": state["age_seconds"],
                    },
                )

                return

            self.send_not_found()

        except ValueError as exc:

            json_response(
                self,
                400,
                {
                    "success": False,
                    "error": str(exc),
                },
            )

        except Exception:

            logger.exception("GET request failed")

            json_response(
                self,
                500,
                {
                    "success": False,
                    "error": "Internal bridge error",
                },
            )

    # ========================================================
    # POST
    # ========================================================

    def do_POST(self) -> None:

        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        try:
            payload = read_json_body(self)

            # ------------------------------------------------
            # CONTROLLER SUBMITS COMMAND
            # ------------------------------------------------

            if path == "/commands":

                if not self.require_global_auth():
                    return

                account_id = payload.get("account_id")
                command = payload.get("command")

                command_id = submit_command(
                    account_id,
                    command,
                )

                json_response(
                    self,
                    202,
                    {
                        "success": True,
                        "command_id": command_id,
                        "status": "queued",
                    },
                )

                return

            # ------------------------------------------------
            # EA SUBMITS COMMAND RESULT
            # ------------------------------------------------

            if (
                path.startswith("/commands/")
                and path.endswith("/result")
            ):

                parts = path.strip("/").split("/")

                if len(parts) != 3:
                    json_response(
                        self,
                        400,
                        {
                            "success": False,
                            "error": "Invalid command result route",
                        },
                    )
                    return

                command_id = unquote(parts[1])

                account_id = payload.get("account_id")
                lease_token = payload.get("lease_token")

                if not valid_identifier(account_id):
                    json_response(
                        self,
                        400,
                        {
                            "success": False,
                            "error": "account_id is required",
                        },
                    )
                    return

                account_id = account_id.strip()

                if not self.require_account_auth(account_id):
                    return

                recorded = record_command_result(
                    command_id=command_id,
                    account_id=account_id,
                    lease_token=lease_token,
                    payload=payload,
                )

                if not recorded:
                    json_response(
                        self,
                        409,
                        {
                            "success": False,
                            "error": (
                                "Command result rejected. "
                                "The command may have expired, "
                                "been reclaimed, or belong "
                                "to another account."
                            ),
                        },
                    )
                    return

                json_response(
                    self,
                    200,
                    {
                        "success": True,
                        "command_id": command_id,
                        "status": "recorded",
                    },
                )

                return

            # ------------------------------------------------
            # EA PUBLISHES BROKER STATE
            # ------------------------------------------------

            if path == "/state":

                account_id = payload.get("account_id")

                if not valid_identifier(account_id):
                    json_response(
                        self,
                        400,
                        {
                            "success": False,
                            "error": "account_id is required",
                        },
                    )
                    return

                account_id = account_id.strip()

                if not self.require_account_auth(account_id):
                    return

                result = save_account_state(
                    account_id,
                    payload,
                )

                json_response(
                    self,
                    200,
                    {
                        "success": True,
                        **result,
                    },
                )

                return

            self.send_not_found()

        except ValueError as exc:

            json_response(
                self,
                400,
                {
                    "success": False,
                    "error": str(exc),
                },
            )

        except Exception:

            logger.exception("POST request failed")

            json_response(
                self,
                500,
                {
                    "success": False,
                    "error": "Internal bridge error",
                },
            )


# ============================================================
# SERVER
# ============================================================

class MT5BridgeServer(ThreadingHTTPServer):

    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64


# ============================================================
# ENTRY POINT
# ============================================================

def main() -> int:

    initialize_database()

    server = MT5BridgeServer(
        (HOST, PORT),
        MT5BridgeHandler,
    )

    logger.info(
        "Gold Scalper MT5 bridge listening on %s:%s",
        HOST,
        PORT,
    )

    logger.info(
        "SQLite database: %s",
        DATABASE_PATH.resolve(),
    )

    try:
        server.serve_forever(
            poll_interval=0.25,
        )

    except KeyboardInterrupt:
        logger.info("Bridge shutdown requested")

    finally:
        server.server_close()
        logger.info("Bridge stopped")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
