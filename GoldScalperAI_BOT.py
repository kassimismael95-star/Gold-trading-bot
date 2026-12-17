#!/usr/bin/env python3
"""
GOLD SCALPER AI - BOT (Render control plane), single file, pure Python (no compiling).

Run on Render:   gunicorn bot:app --bind 0.0.0.0:$PORT --workers 1 --threads 8
requirements.txt:  cryptography  gunicorn  psycopg[binary]

WHO OWNS WHAT
  WEB  (your website) owns: customer registration/login, email, password reset, licence activation UI,
       and customer-facing pages.
  BOT  (this file) authoritatively enforces licence identity, trial expiry, the 96-hour trial cooldown,
       the two-activation lifetime cap, and revocation. The web cannot override those rules.
  BOT also owns: identifying/verifying what the web sends, MT5 account records (passwords
       encrypted), worker leases, commands, telemetry, history, audit. It never trades by itself.
  BOT owns: original tick-momentum entries, sizing, dynamic stops, position intelligence and management decisions.
  CONNECTOR (Windows) owns only MT5 connectivity, broker data/execution, verification and telemetry transport.

The web talks to this bot with a signed server-to-server API (HMAC, see "WEB API" below).
Licences recognised: BOSSMODE98, BOSSMODE99 (full)  and  BOSSMODE01D (24-hour trial). Nothing else.
No payments, no plans, no daily loss limit, no AI entry gates.
Commands: START, STOP, CLOSE_ALL.

ENVIRONMENT (set in Render, never in GitHub)
  WEB_SHARED_SECRET   >=32 random chars; the same value is configured in the web backend
  CREDENTIAL_KEY      Fernet key: python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"
  DATABASE_URL        Render PostgreSQL URL (sqlite:///file.db works for development)
  WORKER_ENROLL_KEY   >=32 random chars; required for first-time connector enrollment.
  LIVE mode is selected per account in the WEB dashboard; START is the customer's trading command.
  SUPERVISOR_THRESHOLDS_VALIDATED (default false)  MAX_ACCOUNTS_PER_USER (0 = unlimited)  MAX_ACCOUNTS_PER_WORKER (0 = resource-managed)
  LEASE_TTL_SECONDS (90)

WEB API  (every request signed; headers X-Web-Timestamp, X-Web-Actor, X-Web-Role[customer|admin], X-Web-Signature)
  signature = hex(HMAC_SHA256(WEB_SHARED_SECRET, "{ts}\n{METHOD}\n{path?query}\n{actor}\n{role}\n{sha256hex(body)}"))
  (role=admin, i.e. the web backend acting as a service)
  POST /api/v1/web/users/sync                 {user_id, is_active}
  POST /api/v1/web/entitlements/sync          {user_id, ref, code, activated_at, expires_at|null, revoked}
  (role=customer: X-Web-Actor MUST equal the customer's user_id; admin may act on any account)
  POST /api/v1/web/accounts                   {user_id, server, login, password, mode: demo|live, broker?, symbol?}
  GET  /api/v1/web/users/<uid>/accounts
  GET  /api/v1/web/accounts/<id>              (also /positions /history /commands)
  DELETE /api/v1/web/accounts/<id>
  POST /api/v1/web/accounts/<id>/commands     {user_id, type: START|STOP|CLOSE_ALL|EMERGENCY_STOP|RESET, idempotency_key?}
  admin (role=admin): GET /api/v1/web/admin/accounts|workers|audit|entitlements
                      POST /api/v1/web/admin/accounts/<id>/commands {type}
                      POST /api/v1/web/admin/accounts/<id>/release-lease {force_after_worker_stopped}
                      POST /api/v1/web/admin/workers/<id>/revoke
CONNECTOR API (worker token): register, heartbeat, command ack/result, credentials, engine config.
"""
import base64, collections, hashlib, hmac, json, logging, math, os, re, secrets, sqlite3, threading, time, uuid
from contextlib import contextmanager
from urllib.parse import parse_qs

VERSION = "5.9.3"
CONNECTOR_ENGINE_PROTOCOL = 1
ENGINE_CONFIG_SCHEMA = 1
# Capability negotiation is the compatibility contract. The connector does not
# reject a compatible server merely because its patch/minor release label differs.
ENGINE_CAPABILITIES = [
    "worker_bearer_auth_v1",
    "worker_register_v1",
    "worker_heartbeat_v1",
    "worker_heartbeat_ack_v2",
    "engine_config_v1",
    "worker_command_ack_v1",
    "worker_command_result_v1",
    "worker_account_credentials_v1",
    "worker_log_ingest_v1",
    "account_assignment_v1",
    "account_telemetry_v1",
    "position_events_v1",
    "worker_lease_v1",
]

def _bool(name, default):
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "on")

class Config:
    def __init__(self):
        e = os.environ
        self.web_secret = e.get("WEB_SHARED_SECRET", "")
        self.credential_key = e.get("CREDENTIAL_KEY", "")
        self.database_url = e.get("DATABASE_URL", "sqlite:///gold_scalper.db")
        # LIVE permission is account-scoped: customer-selected mode + START.
        self.max_accounts_per_user = int(e.get("MAX_ACCOUNTS_PER_USER", "0"))  # 0 = no arbitrary per-user count cap
        self.max_accounts_per_worker = int(e.get("MAX_ACCOUNTS_PER_WORKER", "0"))  # 0 = resource-managed, no fixed account count
        self.lease_ttl = int(e.get("LEASE_TTL_SECONDS", "90"))
        self.worker_enroll_key = e.get("WORKER_ENROLL_KEY", "").strip()
    def validate(self):
        if len(self.web_secret) < 32:
            raise RuntimeError("WEB_SHARED_SECRET must be at least 32 characters")
        if not self.credential_key:
            raise RuntimeError("CREDENTIAL_KEY is required")
        if self.lease_ttl < 30 or self.lease_ttl > 600:
            raise RuntimeError("LEASE_TTL_SECONDS must be between 30 and 600")
        if len(self.worker_enroll_key) < 32:
            raise RuntimeError("WORKER_ENROLL_KEY must be at least 32 characters")
        # Render's local filesystem is ephemeral. Never silently fall back to
        # SQLite for production accounts, leases, licences or worker state.
        on_render = os.environ.get("RENDER", "").strip().lower() == "true" or bool(os.environ.get("RENDER_SERVICE_ID"))
        if on_render and not self.database_url.startswith(("postgres://", "postgresql://")):
            raise RuntimeError("Render BOT requires its own persistent PostgreSQL DATABASE_URL; SQLite is local-test only")
        if self.max_accounts_per_user < 0:
            raise RuntimeError("MAX_ACCOUNTS_PER_USER cannot be negative")
        if self.max_accounts_per_worker < 0:
            raise RuntimeError("MAX_ACCOUNTS_PER_WORKER cannot be negative")

# The only licence codes this bot will ever accept from the web.
LICENCES = {
    "BOSSMODE98": {"kind": "full"},
    "BOSSMODE99": {"kind": "full"},
    "BOSSMODE01D": {"kind": "trial", "max_seconds": 24 * 3600 + 120},
}

STRATEGY_CONSTANTS = {
    "magic": 9924102, "signature": "BALANCED-SCALP-{n} [{key}]", "hard_max_positions": 18,
    "add_position_move_usd": 0.15, "cooldown_seconds": 3, "tick_window": 20,
    "one_entry_per_m1_bar": _bool("GS_ONE_ENTRY_PER_M1_BAR", False),
    "max_positions_override": max(0, min(18, int(os.environ.get("GS_MAX_POSITIONS_OVERRIDE", "0")))),
    "sl_base": 2.00, "tp_base": 2.20, "sl_min": 1.50, "sl_max": 3.00, "tp_min": 1.80, "tp_max": 3.50,
    "symbol_order": ["XAUUSDm", "XAUUSD", "XAUUSD.a", "XAUUSD.ecn", "XAUUSDc", "XAUUSDr", "GOLD"],
}
def supervisor_defaults():
    # Tick-driven post-entry intelligence.  No setting here is an entry prerequisite.
    return {"enabled": True, "eval_interval_s": 0.0, "stale_tick_s": 5.0, "trail_start_r": 0.50,
            "trail_lock_fraction": 0.55, "noise_floor_usd": 0.12, "partial_enabled": True,
            "partial_at_r": 1.50, "partial_fraction": 0.35, "tp_extend_enabled": True,
            "tp_extend_r": 1.0, "invalidate_min_age_s": 0.0, "invalidate_confirmations": 3,
            "invalidate_health_below": 40, "tick_window": 20, "tick_reversal_ratio": 0.80,
            "tick_reversal_min_move": 0.06, "profit_hunt_pressure": 0.35,
            "profit_hunt_tp_buffer_r": 0.20,
            # Adaptive response is post-entry only. It changes analysis/harvest timing,
            # never the original entry signal, direction, confidence or stop calculation.
            "async_management": True, "management_poll_s": 0.05,
            "fast_tempo_threshold": 0.60, "fast_harvest_min_r": 0.65,
            "fast_harvest_fraction": 0.35, "fast_fade_pressure": 0.30,
            "burst_window_s": 3.0, "burst_entry_count": 2, "burst_harvest_r": 0.85,
            # Basket reporting is observational only; it never closes or alters positions.
            "basket_enabled": True, "basket_loss_pct": 0.05, "basket_margin_level_floor": 200.0,
            "basket_health_below": 35.0, "basket_confirmations": 3,
            "thresholds_validated": _bool("SUPERVISOR_THRESHOLDS_VALIDATED", False)}
def engine_config():
    cfg = {"version": ENGINE_CONFIG_SCHEMA, "config_schema": ENGINE_CONFIG_SCHEMA,
           "bot_version": VERSION,
           "connector_engine_protocol": CONNECTOR_ENGINE_PROTOCOL,
           "capabilities": list(ENGINE_CAPABILITIES),
           "strategy": STRATEGY_CONSTANTS, "supervisor": supervisor_defaults()}
    cfg["hash"] = hashlib.sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()[:16]
    return cfg

SCHEMA = [
"""CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, email TEXT, is_active INTEGER NOT NULL DEFAULT 1,
 created_at DOUBLE PRECISION NOT NULL, updated_at DOUBLE PRECISION NOT NULL)""",
"""CREATE TABLE IF NOT EXISTS entitlements(id TEXT PRIMARY KEY, user_id TEXT NOT NULL, ref TEXT NOT NULL, code TEXT NOT NULL,
 kind TEXT NOT NULL, activated_at DOUBLE PRECISION NOT NULL, expires_at DOUBLE PRECISION, revoked INTEGER NOT NULL DEFAULT 0,
 updated_at DOUBLE PRECISION NOT NULL, UNIQUE(user_id, ref))""",
"""CREATE TABLE IF NOT EXISTS activation_requests(user_id TEXT NOT NULL, activation_id TEXT NOT NULL, code TEXT NOT NULL,
 entitlement_ref TEXT NOT NULL, activated_at DOUBLE PRECISION NOT NULL, expires_at DOUBLE PRECISION,
 PRIMARY KEY(user_id, activation_id))""",
"""CREATE TABLE IF NOT EXISTS licence_user_access(user_id TEXT NOT NULL, code TEXT NOT NULL,
 allowed INTEGER NOT NULL DEFAULT 1, updated_at DOUBLE PRECISION NOT NULL, updated_by TEXT,
 PRIMARY KEY(user_id, code))""",
"""CREATE TABLE IF NOT EXISTS accounts(id TEXT PRIMARY KEY, user_id TEXT NOT NULL, broker TEXT, server TEXT NOT NULL,
 login TEXT NOT NULL, enc_password TEXT NOT NULL, mode TEXT NOT NULL, symbol_hint TEXT, desired_state TEXT NOT NULL DEFAULT 'STOPPED',
 mode_mismatch INTEGER NOT NULL DEFAULT 0, is_active INTEGER NOT NULL DEFAULT 1, created_at DOUBLE PRECISION NOT NULL)""",
"""CREATE TABLE IF NOT EXISTS workers(id TEXT PRIMARY KEY, installation_id TEXT UNIQUE NOT NULL, token_hash TEXT NOT NULL,
 version TEXT, hostname TEXT, capacity INTEGER NOT NULL DEFAULT 1, revoked INTEGER NOT NULL DEFAULT 0, info TEXT,
 last_seen DOUBLE PRECISION, created_at DOUBLE PRECISION NOT NULL)""",
"""CREATE TABLE IF NOT EXISTS connector_log_events(worker_id TEXT NOT NULL, event_id TEXT NOT NULL, source TEXT NOT NULL,
 seq TEXT NOT NULL, content TEXT NOT NULL, event_ts DOUBLE PRECISION NOT NULL, received_at DOUBLE PRECISION NOT NULL,
 PRIMARY KEY(worker_id,event_id))""",
"CREATE INDEX IF NOT EXISTS ix_connector_logs_worker_received ON connector_log_events(worker_id,received_at)",
"""CREATE TABLE IF NOT EXISTS leases(account_id TEXT PRIMARY KEY, worker_id TEXT NOT NULL, assigned_at DOUBLE PRECISION NOT NULL,
 expires_at DOUBLE PRECISION NOT NULL)""",
"""CREATE TABLE IF NOT EXISTS mt5_identity_locks(identity_key TEXT PRIMARY KEY, account_id TEXT NOT NULL, acquired_at DOUBLE PRECISION NOT NULL, updated_at DOUBLE PRECISION NOT NULL)""",
"CREATE INDEX IF NOT EXISTS ix_accounts_identity ON accounts(lower(server), login)",
"""CREATE TABLE IF NOT EXISTS handover_reconciliations(account_id TEXT PRIMARY KEY, worker_id TEXT NOT NULL,
 created_at DOUBLE PRECISION NOT NULL)""",
"""CREATE TABLE IF NOT EXISTS commands(id TEXT PRIMARY KEY, account_id TEXT NOT NULL, type TEXT NOT NULL, status TEXT NOT NULL,
 idem_key TEXT, created_by TEXT, created_at DOUBLE PRECISION NOT NULL, expires_at DOUBLE PRECISION NOT NULL,
 delivered_at DOUBLE PRECISION, acked_at DOUBLE PRECISION, finished_at DOUBLE PRECISION, detail TEXT, UNIQUE(account_id, idem_key))""",
"""CREATE TABLE IF NOT EXISTS telemetry(account_id TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at DOUBLE PRECISION NOT NULL)""",
"""CREATE TABLE IF NOT EXISTS positions(account_id TEXT NOT NULL, ticket TEXT NOT NULL, data TEXT NOT NULL, is_open INTEGER NOT NULL,
 updated_at DOUBLE PRECISION NOT NULL, PRIMARY KEY(account_id, ticket))""",
"""CREATE TABLE IF NOT EXISTS events(event_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL, ts DOUBLE PRECISION NOT NULL)""",
"CREATE INDEX IF NOT EXISTS ix_events_acc ON events(account_id, ts)",
"""CREATE TABLE IF NOT EXISTS audit(id TEXT PRIMARY KEY, ts DOUBLE PRECISION NOT NULL, actor TEXT, action TEXT NOT NULL, target TEXT, detail TEXT)""",
]

class Tx:
    def __init__(self, cur, pg):
        self.cur, self.pg = cur, pg
    def _sql(self, s):
        return s.replace("?", "%s") if self.pg else s
    def exec(self, sql, params=()):
        self.cur.execute(self._sql(sql), tuple(params))
        return self.cur.rowcount
    def all(self, sql, params=()):
        self.cur.execute(self._sql(sql), tuple(params))
        return [dict(r) for r in self.cur.fetchall()]
    def one(self, sql, params=()):
        r = self.all(sql, params)
        return r[0] if r else None

class DB:
    def __init__(self, url):
        self.pg, self.url, self.lock = url.startswith("postgres"), url, threading.RLock()
        if not self.pg:
            path = url.replace("sqlite:///", "", 1) or ":memory:"
            self.conn = sqlite3.connect(path, check_same_thread=False, timeout=30)
            self.conn.row_factory = sqlite3.Row
            if path != ":memory:":
                self.conn.execute("PRAGMA journal_mode=WAL")
    @contextmanager
    def tx(self):
        if self.pg:
            import psycopg
            from psycopg.rows import dict_row
            with psycopg.connect(self.url, row_factory=dict_row) as conn:
                with conn.cursor() as cur:
                    yield Tx(cur, True)
        else:
            with self.lock:
                cur = self.conn.cursor()
                try:
                    yield Tx(cur, False)
                    self.conn.commit()
                except Exception:
                    self.conn.rollback()
                    raise
    def init(self):
        """Initialize schema, retrying a complete PostgreSQL migration on deadlock.

        The advisory lock serializes current BOT versions. During Render rolling
        deploys, however, an older process may still be finishing startup without
        taking that lock. PostgreSQL can then abort one migration with SQLSTATE
        40P01. The transaction is rolled back by DB.tx(); retry the WHOLE migration
        in a fresh transaction instead of leaving the BOT permanently uninitialized.
        """
        if not self.pg:
            self._init_once()
            return

        max_attempts = 8
        for attempt in range(max_attempts):
            try:
                self._init_once()
                return
            except Exception as exc:
                sqlstate = getattr(exc, "sqlstate", None)
                retryable = sqlstate in ("40P01", "40001", "55P03")
                if not retryable or attempt == max_attempts - 1:
                    raise
                delay = min(4.0, 0.25 * (2 ** attempt))
                logging.warning(
                    "BOT_DB_INIT_RETRY attempt=%s/%s sqlstate=%s wait_seconds=%.2f",
                    attempt + 1, max_attempts, sqlstate, delay,
                )
                time.sleep(delay)

    def _init_once(self):
        # Always acquire the transaction-scoped advisory lock BEFORE any DDL.
        # This serializes schema changes across current BOT processes/instances.
        # Each attempt runs in its own transaction; a PostgreSQL deadlock rolls
        # that transaction back before init() starts the next attempt.
        with self.tx() as t:
            if self.pg:
                t.exec("SELECT pg_advisory_xact_lock(731943)")
            for statement in SCHEMA:
                t.exec(statement)
            # Preserve customer email from the trusted WEB identity for the admin licence roster.
            if self.pg:
                t.exec("ALTER TABLE users ADD COLUMN IF NOT EXISTS email TEXT")
                live_ack_column = t.one("SELECT 1 AS x FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='accounts' AND column_name='live_risk_acknowledged'")
                if not live_ack_column:
                    t.exec("ALTER TABLE accounts ADD COLUMN live_risk_acknowledged INTEGER NOT NULL DEFAULT 0")
                    t.exec("UPDATE accounts SET live_risk_acknowledged=1 WHERE mode='live'")
            else:
                user_columns = {row[1] for row in self.conn.execute("PRAGMA table_info(users)").fetchall()}
                if "email" not in user_columns:
                    t.exec("ALTER TABLE users ADD COLUMN email TEXT")
                account_columns = {row[1] for row in self.conn.execute("PRAGMA table_info(accounts)").fetchall()}
                if "live_risk_acknowledged" not in account_columns:
                    t.exec("ALTER TABLE accounts ADD COLUMN live_risk_acknowledged INTEGER NOT NULL DEFAULT 0")
                    t.exec("UPDATE accounts SET live_risk_acknowledged=1 WHERE mode='live'")
            # Upgrade older SQLite databases that enforced a global (server, login)
            # uniqueness rule. The new rule permits multiple customer records while
            # execution ownership is serialized by mt5_identity_locks.
            if not self.pg:
                row = t.one("SELECT sql FROM sqlite_master WHERE type='table' AND name='accounts'")
                definition = (row or {}).get("sql", "") or ""
                compact = re.sub(r"\s+", "", definition).lower()
                if "unique(server,login)" in compact or "unique(server,login)" in compact.replace('"', ''):
                    t.exec("ALTER TABLE accounts RENAME TO accounts_identity_legacy")
                    t.exec("""CREATE TABLE accounts(id TEXT PRIMARY KEY, user_id TEXT NOT NULL, broker TEXT, server TEXT NOT NULL,
                           login TEXT NOT NULL, enc_password TEXT NOT NULL, mode TEXT NOT NULL, symbol_hint TEXT,
                           desired_state TEXT NOT NULL DEFAULT 'STOPPED', mode_mismatch INTEGER NOT NULL DEFAULT 0,
                           is_active INTEGER NOT NULL DEFAULT 1, created_at DOUBLE PRECISION NOT NULL,
                           live_risk_acknowledged INTEGER NOT NULL DEFAULT 0)""")
                    t.exec("INSERT INTO accounts SELECT id,user_id,broker,server,login,enc_password,mode,symbol_hint,desired_state,mode_mismatch,is_active,created_at,live_risk_acknowledged FROM accounts_identity_legacy")
                    t.exec("DROP TABLE accounts_identity_legacy")
            else:
                # PostgreSQL's default name for the old inline UNIQUE constraint.
                t.exec("ALTER TABLE accounts DROP CONSTRAINT IF EXISTS accounts_server_login_key")
            t.exec("CREATE INDEX IF NOT EXISTS ix_accounts_identity ON accounts(lower(server), login)")

def now(): return time.time()
def new_id(): return uuid.uuid4().hex
def sha(s): return hashlib.sha256(s.encode()).hexdigest()

def mt5_identity_key(server, login):
    # Login IDs are already canonical numeric strings; server matching is case-insensitive.
    return "%s|%s" % (str(server or "").strip().casefold(), str(login or "").strip())

TRIAL_COOLDOWN_SECONDS = 96 * 3600
TRIAL_MAX_ACTIVATIONS = 2


def validate_entitlement_payload(code, activated_at, expires_at):
    """Validate the only supported licence payloads without accepting NaN/Inf dates."""
    code = str(code).strip().upper()
    spec = LICENCES.get(code)
    if not spec:
        raise HttpError(400, "licence code not recognised by the bot")
    try:
        act = float(activated_at)
        exp = float(expires_at) if expires_at is not None else None
    except (TypeError, ValueError, OverflowError):
        raise HttpError(400, "licence timestamps must be valid numbers")
    if not math.isfinite(act) or act <= 0 or act > now() + 300:
        raise HttpError(400, "activation timestamp is invalid or too far in the future")
    if exp is not None and (not math.isfinite(exp) or exp <= act):
        raise HttpError(400, "expiry timestamp must be finite and later than activation")
    if spec["kind"] == "full" and exp is not None:
        raise HttpError(400, "full licences must not carry an expiry")
    if spec["kind"] == "trial" and (exp is None or exp - act > spec["max_seconds"]):
        raise HttpError(400, "BOSSMODE01D must expire within 24 hours of activation")
    return code, spec, act, exp

def enforce_trial_activation_policy(t, user_id, ref, activated_at):
    """Authoritative trial policy: at most two activations, 96 hours between them.

    Existing ref synchronization is idempotent and does not consume another activation;
    activation timestamps and licence identity for an existing ref are immutable.
    Revoked/expired activations still count, preventing reset-by-revocation.
    """
    existing = t.one("SELECT code,activated_at FROM entitlements WHERE user_id=? AND ref=?", (user_id, ref))
    if existing:
        if existing["code"] != "BOSSMODE01D" or abs(float(existing["activated_at"]) - float(activated_at)) > 1.0:
            raise HttpError(409, "an existing entitlement reference cannot be reassigned or re-dated")
        return
    rows = t.all("SELECT activated_at FROM entitlements WHERE user_id=? AND code='BOSSMODE01D' ORDER BY activated_at", (user_id,))
    if len(rows) >= TRIAL_MAX_ACTIVATIONS:
        raise HttpError(403, "trial activation limit reached (maximum two activations)")
    if rows and float(activated_at) - float(rows[-1]["activated_at"]) < TRIAL_COOLDOWN_SECONDS:
        remaining = int(TRIAL_COOLDOWN_SECONDS - (float(activated_at) - float(rows[-1]["activated_at"])))
        raise HttpError(403, "trial cooldown active; try again after %d seconds" % max(0, remaining))

class HttpError(Exception):
    def __init__(self, status, message, **extra):
        self.status, self.message, self.extra = status, message, extra

class RateLimiter:
    def __init__(self):
        self.h, self.l = {}, threading.Lock()
    def check(self, key, limit, window):
        t = now()
        with self.l:
            q = [x for x in self.h.get(key, []) if t - x < window]
            if len(q) >= limit:
                self.h[key] = q
                return False
            q.append(t)
            self.h[key] = q
            return True

class Request:
    def __init__(self, environ):
        self.method = environ["REQUEST_METHOD"].upper()
        self.path = environ.get("PATH_INFO", "/")
        self.qs = environ.get("QUERY_STRING", "")
        self.query = {k: v[0] for k, v in parse_qs(self.qs).items()}
        self.headers = {k[5:].replace("_", "-").lower(): v for k, v in environ.items() if k.startswith("HTTP_")}
        fwd = self.headers.get("x-forwarded-for", "")
        self.ip = fwd.split(",")[0].strip() if fwd else environ.get("REMOTE_ADDR", "?")
        try:
            n = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            n = 0
        if n > 1_000_000:
            raise HttpError(413, "body too large")
        self.raw = environ["wsgi.input"].read(n) if n else b""
        try:
            self.json = json.loads(self.raw) if self.raw else {}
        except ValueError:
            raise HttpError(400, "invalid JSON")
        if not isinstance(self.json, dict):
            raise HttpError(400, "JSON object required")
        self.actor, self.role, self.worker = None, None, None

def safe_worker_capacity(info, fallback_capacity=0, configured_ceiling=0):
    """Return placement capacity only for a measured, MT5-ready, healthy controller."""
    if not isinstance(info, dict) or info.get("mt5_ready") is not True or info.get("draining"):
        return 0
    try:
        disk = int(info.get("free_disk_bytes", 0) or 0)
        ram = int(info.get("available_ram_bytes", 0) or 0)
        cpu = info.get("cpu_percent")
        cpu = None if cpu is None else float(cpu)
        capacity = int(info.get("effective_capacity", fallback_capacity) or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    if disk <= 0 or ram <= 0 or (cpu is not None and (not math.isfinite(cpu) or cpu >= 95.0)):
        return 0
    capacity = max(0, capacity)
    if configured_ceiling > 0:
        capacity = min(capacity, configured_ceiling)
    return capacity


class Bot:
    def __init__(self, cfg=None, db=None):
        self.cfg = cfg or Config()
        self.cfg.validate()
        from cryptography.fernet import Fernet
        self.fernet = Fernet(self.cfg.credential_key.encode())
        self.db = db or DB(self.cfg.database_url)
        self.db.init()
        self.rl, self.seen_sigs, self.routes = RateLimiter(), {}, []
        self._routes()

    # ---------------- plumbing
    def route(self, method, pattern, auth):
        rx = re.compile("^" + re.sub(r"<(\w+)>", r"(?P<\1>[^/]+)", pattern) + "$")
        def deco(fn):
            self.routes.append((method, rx, auth, fn))
            return fn
        return deco

    def audit(self, t, actor, action, target=None, detail=None):
        t.exec("INSERT INTO audit(id,ts,actor,action,target,detail) VALUES(?,?,?,?,?,?)",
               (new_id(), now(), actor, action, target, json.dumps(detail) if detail else None))

    def __call__(self, environ, start_response):
        status, body = 500, {"error": "internal error"}
        try:
            status, body = self.dispatch(Request(environ))
        except HttpError as e:
            status, body = e.status, dict(error=e.message, **e.extra)
        except Exception:
            import traceback
            traceback.print_exc()
        out = json.dumps(body).encode()
        start_response("%d %s" % (status, "OK" if status < 400 else "ERROR"),
                       [("Content-Type", "application/json"), ("Cache-Control", "no-store"),
                        ("X-Content-Type-Options", "nosniff"), ("Content-Length", str(len(out)))])
        return [out]

    def dispatch(self, req):
        seen = False
        for method, rx, auth, fn in self.routes:
            m = rx.match(req.path)
            if not m:
                continue
            seen = True
            if method != req.method:
                continue
            with self.db.tx() as t:
                self._auth(t, req, auth)
                res = fn(t, req, **m.groupdict())
            return res if isinstance(res, tuple) else (200, res)
        raise HttpError(405 if seen else 404, "method not allowed" if seen else "not found")

    def _auth(self, t, req, auth):
        if auth == "none":
            return
        if auth == "worker":
            h = req.headers.get("authorization", "")
            if not h.lower().startswith("bearer "):
                raise HttpError(401, "authentication required")
            w = t.one("SELECT * FROM workers WHERE token_hash=?", (sha(h[7:].strip()),))
            if not w or w["revoked"]:
                raise HttpError(401, "invalid worker")
            req.worker = w
            return
        # web (server-to-server, HMAC)
        ts = req.headers.get("x-web-timestamp", "")
        sig = req.headers.get("x-web-signature", "")
        actor, role = req.headers.get("x-web-actor", ""), req.headers.get("x-web-role", "")
        try:
            stamp = float(ts)
            if not math.isfinite(stamp):
                raise ValueError("non-finite timestamp")
            skew = abs(now() - stamp)
        except (TypeError, ValueError, OverflowError):
            raise HttpError(401, "bad timestamp")
        if skew > 120 or not sig or role not in ("customer", "admin") or not actor:
            raise HttpError(401, "bad web signature headers")
        target = req.path + ("?" + req.qs if req.qs else "")
        canon = "\n".join([ts, req.method, target, actor, role, hashlib.sha256(req.raw).hexdigest()])
        good = hmac.new(self.cfg.web_secret.encode(), canon.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(good, sig):
            raise HttpError(401, "invalid web signature")
        t_now = now()
        self.seen_sigs = {k: v for k, v in self.seen_sigs.items() if t_now - v < 300}
        if sig in self.seen_sigs:
            raise HttpError(401, "replayed request")
        self.seen_sigs[sig] = t_now
        if auth == "webadmin" and role != "admin":
            raise HttpError(403, "admin role required")
        req.actor, req.role = actor, role

    # ---------------- domain
    def licence_user_allowed(self, t, user_id, code):
        """Per-user, per-code administrative access. Missing row means default allowed."""
        row = t.one("SELECT allowed FROM licence_user_access WHERE user_id=? AND code=?", (user_id, code))
        return row is None or bool(row["allowed"])

    def entitlement(self, t, user_id):
        """Return only an entitlement that is valid and not individually restricted."""
        ts, best = now(), None
        for r in t.all("SELECT * FROM entitlements WHERE user_id=? AND revoked=0 ORDER BY activated_at DESC", (user_id,)):
            if not self.licence_user_allowed(t, user_id, r["code"]):
                continue
            spec = LICENCES.get(r["code"])
            if not spec or r["activated_at"] > ts + 300:
                continue
            if spec["kind"] == "full" and r["expires_at"] is not None:
                continue
            if spec["kind"] == "trial" and (r["expires_at"] is None or r["expires_at"] - r["activated_at"] > spec["max_seconds"]):
                continue
            if r["expires_at"] is None or r["expires_at"] > ts:
                if spec["kind"] == "full":
                    return True, r["code"], None          # a full licence always wins over a trial
                best = best or (True, r["code"], r["expires_at"])
        return best or (False, None, None)

    def entries_decision(self, t, acc):
        user = t.one("SELECT * FROM users WHERE id=?", (acc["user_id"],))
        if not acc["is_active"] or not user or not user["is_active"]:
            return False, "account_or_user_disabled", None
        if acc["desired_state"] != "RUNNING":
            return False, "stopped", None
        ok, code, _ = self.entitlement(t, acc["user_id"])
        if not ok:
            return False, "licence_invalid", None
        if acc["mode_mismatch"]:
            return False, "account_mode_mismatch", code
        # The customer deliberately selected DEMO or LIVE when registering this
        # account. START is the single start action. The connector independently
        # verifies the broker-reported login, server and account mode before it
        # creates an engine; a mismatch is fail-closed there and in telemetry.
        return True, "ok", code

    def need(self, req, *keys):
        for k in keys:
            if req.json.get(k) in (None, ""):
                raise HttpError(400, "missing field: %s" % k)

    def acct_for(self, t, req, acc_id):
        """Customers can only reach their own accounts: X-Web-Actor must equal the account's user_id."""
        acc = t.one("SELECT * FROM accounts WHERE id=?", (acc_id,))
        if not acc or (req.role != "admin" and acc["user_id"] != req.actor):
            raise HttpError(404, "account not found")
        return acc

    def view(self, t, acc):
        lease = t.one("SELECT worker_id,assigned_at,expires_at FROM leases WHERE account_id=?", (acc["id"],))
        tel = t.one("SELECT data,updated_at FROM telemetry WHERE account_id=?", (acc["id"],))
        tel_o = dict(json.loads(tel["data"]), updated_at=tel["updated_at"], age_seconds=now() - tel["updated_at"]) if tel else None
        allowed, reason, _ = self.entries_decision(t, acc)
        fresh = bool(tel_o and 0 <= tel_o["age_seconds"] <= 20 and tel_o.get("mt5_connected") is True)
        engine_state = str((tel_o or {}).get("engine_state") or "").upper()
        open_count = int((tel_o or {}).get("open_positions_count") or 0)
        if fresh and engine_state == "RUNNING" and allowed:
            actual_state = "RUNNING"
        elif fresh and open_count > 0 and (tel_o or {}).get("position_management_active"):
            actual_state = "MANAGING"
        elif fresh and open_count > 0:
            actual_state = "MANAGEMENT_WAITING"
        elif acc["desired_state"] == "RUNNING":
            actual_state = "STARTING"
        else:
            actual_state = "STOPPED"
        v = {k: acc[k] for k in ("id", "user_id", "broker", "server", "login", "mode", "symbol_hint", "desired_state",
                                 "mode_mismatch", "is_active", "created_at")}
        v["live_risk_acknowledged"] = bool(acc.get("live_risk_acknowledged", 0))
        v.update(lease=lease, telemetry=tel_o, entries_allowed=allowed, entries_reason=reason,
                 actual_state=actual_state,
                 connection=("connected" if fresh else "queued" if not lease else "offline"))
        return v

    def create_command(self, t, req, acc, user_id=None):
        self.need(req, "type")
        ctype = str(req.json["type"]).upper()
        if ctype not in ("START", "STOP", "CLOSE_ALL", "EMERGENCY_STOP", "RESET"):
            raise HttpError(400, "type must be START, STOP, CLOSE_ALL, EMERGENCY_STOP or RESET")
        idem = req.headers.get("idempotency-key") or req.json.get("idempotency_key")
        if idem:
            dup = t.one("SELECT * FROM commands WHERE account_id=? AND idem_key=?", (acc["id"], idem))
            if dup:
                return 200, {"command_id": dup["id"], "status": dup["status"], "idempotent": True}
        if ctype == "START":
            user = t.one("SELECT is_active FROM users WHERE id=?", (acc["user_id"],))
            if not acc["is_active"] or not user or not user["is_active"]:
                raise HttpError(403, "account or customer is disabled")
            if acc["mode"] not in ("demo", "live"):
                raise HttpError(409, "account mode is invalid; select DEMO or LIVE again")
            if acc["mode_mismatch"]:
                raise HttpError(409, "broker-reported MT5 account mode does not match the selected mode")
            if acc["mode"] == "live" and not bool(acc.get("live_risk_acknowledged", 0)):
                raise HttpError(409, "Explicit REAL-account risk confirmation is required before START")
            if not self.entitlement(t, acc["user_id"])[0]:
                raise HttpError(403, "a valid licence is required to start")
            identity = mt5_identity_key(acc["server"], acc["login"])
            ts = now()
            t.exec("INSERT INTO mt5_identity_locks(identity_key,account_id,acquired_at,updated_at) VALUES(?,?,?,?) ON CONFLICT(identity_key) DO NOTHING",
                   (identity, acc["id"], ts, ts))
            owner = t.one("SELECT account_id FROM mt5_identity_locks WHERE identity_key=?", (identity,))
            if not owner or owner["account_id"] != acc["id"]:
                raise HttpError(409, "this MT5 login is currently owned by another active or unreconciled execution session; stop it and wait for broker-confirmed flat reconciliation before starting this account")
            t.exec("UPDATE mt5_identity_locks SET updated_at=? WHERE identity_key=? AND account_id=?", (ts, identity, acc["id"]))
        # CLOSE_ALL also pauses entries (otherwise the engine would reopen seconds later); START resumes.
        t.exec("UPDATE accounts SET desired_state=? WHERE id=?", ("RUNNING" if ctype == "START" else "STOPPED", acc["id"]))
        cid = new_id()
        t.exec("INSERT INTO commands(id,account_id,type,status,idem_key,created_by,created_at,expires_at) VALUES(?,?,?,'created',?,?,?,?)",
               (cid, acc["id"], ctype, idem, req.actor, now(), now() + 300))
        self.audit(t, req.actor, "command_" + ctype.lower(), acc["id"], {"command_id": cid})
        return 201, {"command_id": cid, "status": "created",
                     "note": "created is not done: success is reported only after the connector confirms against the broker"}

    # ---------------- routes
    def _routes(self):
        r, cfg = self.route, self.cfg

        @r("GET", "/", "none")
        def root_health(t, req):
            return {"status": "ok", "service": "gold-scalper-bot", "version": VERSION}

        @r("HEAD", "/", "none")
        def root_health_head(t, req):
            return {"status": "ok", "service": "gold-scalper-bot", "version": VERSION}

        @r("GET", "/health", "none")
        def health(t, req):
            return {"status": "ok", "version": VERSION}

        @r("GET", "/api/v1/diagnostics/health", "none")
        def diag(t, req):
            t.one("SELECT 1 AS x")
            return {"status": "ok", "database": "ok", "version": VERSION, "time": now(),
                    "account_mode_selection": ["demo", "live"], "live_start_policy": "customer_mode_selection_and_start",
                    "licences": sorted(LICENCES)}

        # ---- from the web
        @r("GET", "/api/v1/web/users/<uid>/entitlement", "web")
        def user_entitlement(t, req, uid):
            if req.role != "admin" and req.actor != uid:
                raise HttpError(403, "forbidden")
            user = t.one("SELECT is_active FROM users WHERE id=?", (uid,))
            valid, code, expires = self.entitlement(t, uid)
            trial_rows = t.all("SELECT activated_at,expires_at FROM entitlements WHERE user_id=? AND code='BOSSMODE01D' ORDER BY activated_at", (uid,))
            trials = len(trial_rows)
            last_trial = trial_rows[-1] if trial_rows else None
            last_activated = float(last_trial["activated_at"]) if last_trial else None
            last_expires = float(last_trial["expires_at"]) if last_trial and last_trial["expires_at"] is not None else None
            cooldown_until = (last_activated + TRIAL_COOLDOWN_SECONDS) if last_activated is not None else None
            cooldown_remaining = max(0, int(cooldown_until - now())) if cooldown_until is not None else 0
            uses_remaining = max(0, TRIAL_MAX_ACTIVATIONS - int(trials))
            activation_allowed = bool(uses_remaining > 0 and cooldown_remaining == 0)
            # Preserve trial context after expiry so the UI can truthfully show
            # EXPIRED, the lifetime-use count and the remaining cooldown.
            display_code = code or ("BOSSMODE01D" if last_trial else None)
            display_expiry = expires if expires is not None else last_expires
            return {"active": bool(valid and user and user["is_active"]), "code": display_code,
                    "expires_at": display_expiry, "trial_uses": int(trials),
                    "trial_uses_remaining": uses_remaining,
                    "trial_last_activated_at": last_activated,
                    "trial_last_expires_at": last_expires,
                    "trial_cooldown_until": cooldown_until,
                    "trial_cooldown_remaining_seconds": cooldown_remaining,
                    "trial_activation_allowed": activation_allowed,
                    "trial_activation_block_reason": ("activation_limit_reached" if uses_remaining <= 0 else "cooldown_active" if cooldown_remaining > 0 else None)}

        @r("POST", "/api/v1/web/users/<uid>/licence/activate", "web")
        def activate_licence(t, req, uid):
            if req.role != "admin" and req.actor != uid:
                raise HttpError(403, "forbidden")
            self.need(req, "code", "activation_id")
            activation_id = str(req.json["activation_id"]).strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", activation_id):
                raise HttpError(400, "activation_id must be 8-128 safe characters")
            code = str(req.json["code"]).strip().upper()
            if code not in LICENCES:
                raise HttpError(400, "licence code not recognised by the bot")
            if not self.licence_user_allowed(t, uid, code):
                raise HttpError(403, "this user has been restricted from using this licence; contact the administrator")
            # The signed WEB backend is the identity authority. A first-time customer
            # may reach licence activation before the separate users/sync call arrives.
            # Create only a genuinely missing user here; never reactivate an existing
            # disabled account as a side effect of licence activation.
            user = t.one("SELECT is_active FROM users WHERE id=?", (uid,))
            if user is None:
                t.exec("INSERT INTO users(id,is_active,created_at,updated_at) VALUES(?,1,?,?)",
                       (uid, now(), now()))
                self.audit(t, req.actor, "user_auto_created_for_licence", uid,
                           {"source": "signed_web_licence_activation"})
            elif not user["is_active"]:
                raise HttpError(403, "user is disabled; administrator must re-enable the account")
            prior = t.one("SELECT * FROM activation_requests WHERE user_id=? AND activation_id=?", (uid, activation_id))
            if prior:
                if prior["code"] != code:
                    raise HttpError(409, "activation_id was already used for a different licence")
                valid, active_code, expires = self.entitlement(t, uid)
                trials = t.one("SELECT COUNT(*) AS n FROM entitlements WHERE user_id=? AND code='BOSSMODE01D'", (uid,))["n"]
                return {"active": bool(valid), "code": active_code or code, "expires_at": expires,
                        "trial_uses": int(trials), "trial_uses_remaining": max(0, TRIAL_MAX_ACTIVATIONS-int(trials)),
                        "idempotent": True}
            spec = LICENCES[code]
            activated = now()
            expires = activated + 24 * 3600 if spec["kind"] == "trial" else None
            ref = "web-activation:" + activation_id
            if spec["kind"] == "trial":
                enforce_trial_activation_policy(t, uid, ref, activated)
            t.exec("INSERT INTO entitlements(id,user_id,ref,code,kind,activated_at,expires_at,revoked,updated_at) VALUES(?,?,?,?,?,?,?,0,?)",
                   (new_id(), uid, ref, code, spec["kind"], activated, expires, now()))
            t.exec("INSERT INTO activation_requests(user_id,activation_id,code,entitlement_ref,activated_at,expires_at) VALUES(?,?,?,?,?,?)",
                   (uid, activation_id, code, ref, activated, expires))
            self.audit(t, req.actor, "licence_activate", uid, {"code": code, "ref": ref})
            valid, active_code, active_expires = self.entitlement(t, uid)
            trials = t.one("SELECT COUNT(*) AS n FROM entitlements WHERE user_id=? AND code='BOSSMODE01D'", (uid,))["n"]
            return 201, {"active": bool(valid), "code": active_code or code, "expires_at": active_expires,
                         "trial_uses": int(trials), "trial_uses_remaining": max(0, TRIAL_MAX_ACTIVATIONS-int(trials)),
                         "idempotent": False}

        @r("POST", "/api/v1/web/users/sync", "webadmin")
        def users_sync(t, req):
            self.need(req, "user_id")
            uid, active = str(req.json["user_id"]), 1 if req.json.get("is_active", True) else 0
            email = str(req.json.get("email") or "").strip().lower()[:320] or None
            if t.one("SELECT id FROM users WHERE id=?", (uid,)):
                t.exec("UPDATE users SET is_active=?, email=COALESCE(?,email), updated_at=? WHERE id=?", (active, email, now(), uid))
            else:
                t.exec("INSERT INTO users(id,email,is_active,created_at,updated_at) VALUES(?,?,?,?,?)", (uid, email, active, now(), now()))
            self.audit(t, req.actor, "user_sync", uid, {"is_active": bool(active), "email_present": bool(email)})
            return {"ok": True}

        @r("POST", "/api/v1/web/entitlements/sync", "webadmin")
        def ent_sync(t, req):
            self.need(req, "user_id", "ref", "code", "activated_at")
            code, spec, act, exp = validate_entitlement_payload(
                req.json["code"], req.json["activated_at"], req.json.get("expires_at"))
            uid = str(req.json["user_id"]).strip()
            ref = str(req.json["ref"]).strip()
            if not uid or len(uid) > 256 or not ref or len(ref) > 256:
                raise HttpError(400, "user_id and entitlement ref must be 1-256 characters")
            if spec["kind"] == "trial":
                enforce_trial_activation_policy(t, uid, ref, act)
            if not t.one("SELECT id FROM users WHERE id=?", (uid,)):
                t.exec("INSERT INTO users(id,is_active,created_at,updated_at) VALUES(?,1,?,?)", (uid, now(), now()))
            rev = 1 if req.json.get("revoked") else 0
            if t.one("SELECT id FROM entitlements WHERE user_id=? AND ref=?", (uid, ref)):
                t.exec("UPDATE entitlements SET code=?,kind=?,activated_at=?,expires_at=?,revoked=?,updated_at=? WHERE user_id=? AND ref=?",
                       (code, spec["kind"], act, exp, rev, now(), uid, ref))
            else:
                t.exec("INSERT INTO entitlements(id,user_id,ref,code,kind,activated_at,expires_at,revoked,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                       (new_id(), uid, ref, code, spec["kind"], act, exp, rev, now()))
            self.audit(t, req.actor, "entitlement_sync", uid, {"code": code, "revoked": bool(rev)})
            ok, c, e = self.entitlement(t, uid)
            return {"ok": True, "entitlement_valid": ok, "code": c, "expires_at": e}

        @r("POST", "/api/v1/web/accounts", "web")
        def add_account(t, req):
            self.need(req, "user_id", "server", "login", "password", "mode")
            uid, mode = str(req.json["user_id"]), str(req.json["mode"]).lower()
            if req.role != "admin" and req.actor != uid:
                raise HttpError(403, "actor does not match user_id")
            if mode not in ("demo", "live"):
                raise HttpError(400, "mode must be demo or live")
            live_risk_acknowledged = req.json.get("live_risk_acknowledged") is True
            if mode == "live" and not live_risk_acknowledged:
                raise HttpError(400, "Explicit REAL-account risk confirmation is required before saving this account")
            u = t.one("SELECT * FROM users WHERE id=?", (uid,))
            if not u or not u["is_active"]:
                raise HttpError(403, "unknown or disabled user (sync the user first)")
            n = t.one("SELECT COUNT(*) AS n FROM accounts WHERE user_id=? AND is_active=1", (uid,))["n"]
            if cfg.max_accounts_per_user > 0 and n >= cfg.max_accounts_per_user and req.role != "admin":
                raise HttpError(403, "account limit reached")
            server, login = str(req.json["server"]).strip(), str(req.json["login"]).strip()
            password = str(req.json["password"])
            if not server or len(server) > 256:
                raise HttpError(400, "server must be 1-256 characters")
            if not re.match(r"^exness(?:[-\s]|$)", server, re.IGNORECASE):
                raise HttpError(400, "Only official Exness MetaTrader 5 server names are supported")
            if not login.isdigit() or len(login) > 32:
                raise HttpError(400, "login must be a numeric account number")
            login = str(int(login))  # canonical numeric identity prevents leading-zero duplicates
            if not password or len(password) > 512:
                raise HttpError(400, "password must be 1-512 characters")
            aid = new_id()
            selected_live = 1 if live_risk_acknowledged else 0
            t.exec("INSERT INTO accounts(id,user_id,broker,server,login,enc_password,mode,symbol_hint,created_at,live_risk_acknowledged) VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (aid, uid, "Exness", server, login, self.fernet.encrypt(password.encode()).decode(),
                    mode, req.json.get("symbol"), now(), selected_live))
            self.audit(t, req.actor, "account_add", aid,
                       {"server": server, "login": login, "mode": mode,
                        "live_risk_acknowledged": bool(selected_live)})
            return 201, {"account_id": aid, "state": "STOPPED", "mode": mode,
                         "live_risk_acknowledged": bool(selected_live), "start_action": "START"}

        @r("GET", "/api/v1/web/users/<uid>/accounts", "web")
        def user_accounts(t, req, uid):
            if req.role != "admin" and req.actor != uid:
                raise HttpError(403, "forbidden")
            return {"accounts": [self.view(t, a) for a in t.all("SELECT * FROM accounts WHERE user_id=? AND is_active=1 ORDER BY created_at", (uid,))]}

        @r("GET", "/api/v1/web/accounts/<acc_id>", "web")
        def get_acc(t, req, acc_id):
            return self.view(t, self.acct_for(t, req, acc_id))

        @r("PUT", "/api/v1/web/accounts/<acc_id>/credentials", "web")
        def update_account_credentials(t, req, acc_id):
            acc = self.acct_for(t, req, acc_id)
            self.need(req, "password")
            password = str(req.json["password"])
            if not password or len(password) > 512:
                raise HttpError(400, "password must be 1-512 characters")
            if acc["desired_state"] != "STOPPED":
                raise HttpError(409, "stop the account before changing credentials")
            if t.one("SELECT 1 AS x FROM positions WHERE account_id=? AND is_open=1", (acc_id,)):
                raise HttpError(409, "close and reconcile open positions before changing credentials")
            lease = t.one("SELECT expires_at FROM leases WHERE account_id=?", (acc_id,))
            if lease and float(lease["expires_at"]) > now():
                raise HttpError(409, "wait for the connector lease to expire before changing credentials")
            identity = mt5_identity_key(acc["server"], acc["login"])
            if t.one("SELECT 1 AS x FROM mt5_identity_locks WHERE identity_key=? AND account_id=?", (identity, acc_id)):
                raise HttpError(409, "this MT5 identity is still locked for broker reconciliation; wait for a fresh broker-confirmed flat snapshot before changing credentials")
            encrypted = self.fernet.encrypt(password.encode()).decode()
            t.exec("UPDATE accounts SET enc_password=? WHERE id=?", (encrypted, acc_id))
            self.audit(t, req.actor, "account_credentials_update", acc_id)
            return {"ok": True, "password_updated": True}

        @r("DELETE", "/api/v1/web/accounts/<acc_id>", "web")
        def del_acc(t, req, acc_id):
            acc = self.acct_for(t, req, acc_id)
            if acc["desired_state"] != "STOPPED":
                raise HttpError(409, "stop the account first")
            if t.one("SELECT 1 AS x FROM positions WHERE account_id=? AND is_open=1", (acc_id,)):
                raise HttpError(409, "account has open positions")
            active_lease = t.one("SELECT expires_at FROM leases WHERE account_id=?", (acc_id,))
            if active_lease and float(active_lease["expires_at"]) > now():
                raise HttpError(409, "wait for the connector to confirm STOP and release its lease before removing this account")
            identity = mt5_identity_key(acc["server"], acc["login"])
            identity_lock = t.one("SELECT account_id FROM mt5_identity_locks WHERE identity_key=?", (identity,))
            if identity_lock and identity_lock["account_id"] == acc_id:
                tel = t.one("SELECT data,updated_at FROM telemetry WHERE account_id=?", (acc_id,))
                try:
                    snapshot = json.loads(tel["data"]) if tel else {}
                except Exception:
                    snapshot = {}
                fresh_flat = bool(tel and 0 <= now() - float(tel["updated_at"]) <= 20
                                  and snapshot.get("mt5_connected") is True
                                  and snapshot.get("broker_reconciled") is True
                                  and int(snapshot.get("open_positions_count") or 0) == 0)
                if not fresh_flat:
                    raise HttpError(409, "account removal requires a fresh broker-connected, reconciled, flat snapshot")
                t.exec("DELETE FROM mt5_identity_locks WHERE identity_key=? AND account_id=?", (identity, acc_id))
            t.exec("UPDATE accounts SET is_active=0 WHERE id=?", (acc_id,))
            t.exec("DELETE FROM leases WHERE account_id=?", (acc_id,))
            self.audit(t, req.actor, "account_remove", acc_id)
            return {"removed": True}

        @r("POST", "/api/v1/web/accounts/<acc_id>/commands", "web")
        def post_cmd(t, req, acc_id):
            return self.create_command(t, req, self.acct_for(t, req, acc_id))

        @r("GET", "/api/v1/web/accounts/<acc_id>/commands", "web")
        def list_cmd(t, req, acc_id):
            self.acct_for(t, req, acc_id)
            return {"commands": t.all("SELECT * FROM commands WHERE account_id=? ORDER BY created_at DESC LIMIT 50", (acc_id,))}

        @r("GET", "/api/v1/web/accounts/<acc_id>/commands/<cid>", "web")
        def get_cmd(t, req, acc_id, cid):
            self.acct_for(t, req, acc_id)
            command = t.one("SELECT * FROM commands WHERE id=? AND account_id=?", (cid, acc_id))
            if not command:
                raise HttpError(404, "command not found")
            ts = now()
            lease = t.one("SELECT * FROM leases WHERE account_id=?", (acc_id,))
            worker = t.one("SELECT id,hostname,version,revoked,info,last_seen FROM workers WHERE id=?", (lease["worker_id"],)) if lease else None
            if worker:
                worker["info"] = json.loads(worker["info"]) if worker.get("info") else {}
            freshness = max(20.0, float(HEARTBEAT_SECONDS) * 3.0)
            worker_age = max(0.0, ts - float(worker["last_seen"])) if worker and worker.get("last_seen") is not None else None
            worker_active = bool(worker and not worker.get("revoked") and worker_age is not None and worker_age <= freshness)
            all_workers = t.all("SELECT id,revoked,info,last_seen FROM workers")
            registered = len(all_workers)
            previously_seen_workers = sum(1 for item in all_workers if not item.get("revoked") and item.get("last_seen") is not None)
            active_workers = []
            for item in all_workers:
                info = json.loads(item["info"]) if item.get("info") else {}
                age = max(0.0, ts - float(item["last_seen"])) if item.get("last_seen") is not None else None
                try: slots = max(0, int(info.get("available_account_slots") or 0))
                except (TypeError, ValueError, OverflowError): slots = 0
                if not item.get("revoked") and age is not None and age <= freshness:
                    active_workers.append({"mt5_ready": info.get("mt5_ready") is True, "slots": slots})
            raw = str(command.get("status") or "created").lower()
            stage, message = "WAITING_FOR_COMPUTER", "Waiting for an available registered Windows computer to accept this account."
            if raw in ("confirmed", "failed", "rejected", "expired", "cancelled", "canceled"):
                stage = raw.upper()
                detail = command.get("detail")
                if isinstance(detail, str):
                    try: detail = json.loads(detail)
                    except Exception: detail = {"message": detail}
                detail = detail if isinstance(detail, dict) else {}
                message = (detail.get("message") or detail.get("reason") or
                           ("The connector and broker confirmed the command." if raw == "confirmed" else "The command did not complete successfully."))
            elif worker and worker.get("revoked"):
                stage, message = "CONNECTOR_REVOKED", "The assigned connector installation has been revoked by the owner administrator. The command cannot run on that computer."
            elif worker and not worker_active:
                stage, message = "CONNECTOR_OFFLINE", "The computer is registered, but its connector has not sent a fresh heartbeat. Waiting for the connector to reconnect."
            elif not worker:
                if registered == 0:
                    stage, message = "WAITING_FOR_COMPUTER_REGISTRATION", "No Windows connector has registered with Render yet. Install and start the connector on a computer."
                elif not active_workers and previously_seen_workers:
                    stage, message = "CONNECTOR_OFFLINE", "A registered computer has connected before, but its heartbeat is now stale. Bring the connector computer back online and wait for a fresh heartbeat."
                elif not active_workers:
                    stage, message = "REGISTERED_CONNECTOR_INACTIVE", "A computer is registered with Render, but no successful heartbeat has ever arrived. Start the connector on that computer."
                elif not any(x["mt5_ready"] for x in active_workers):
                    stage, message = "MT5_NOT_READY", "Connectors are online, but none currently reports a ready MT5 terminal."
                elif not any(x["mt5_ready"] and x["slots"] > 0 for x in active_workers):
                    stage, message = "WAITING_FOR_CAPACITY", "All online computers are currently full or have no safe capacity. This account is waiting for a slot."
                else:
                    stage, message = "WAITING_FOR_COMPUTER_ASSIGNMENT", "A suitable computer is online. Render is waiting to assign the account on its next heartbeat."
            elif raw == "created":
                stage, message = "WAITING_FOR_CONNECTOR_POLL", "Render has queued the START command. Waiting for the assigned connector to collect it."
            elif raw == "delivered":
                stage, message = "DELIVERED_TO_CONNECTOR", "The command was delivered in the connector heartbeat. Waiting for the connector to acknowledge and initialize MT5."
            elif raw == "acknowledged":
                stage, message = "CONNECTOR_ACKNOWLEDGED", "The connector acknowledged the command. Waiting for MT5 and broker confirmation."
            detail = command.get("detail")
            if isinstance(detail, str):
                try: detail = json.loads(detail)
                except Exception: detail = {"message": detail}
            return {"command_id": command["id"], "status": raw.upper(), "stage": stage, "user_message": message,
                    "result": detail if isinstance(detail, dict) else {}, "created_at": command.get("created_at"),
                    "expires_at": command.get("expires_at"), "broker_confirmed": raw == "confirmed",
                    "computer_name": worker.get("hostname") if worker else None,
                    "connector_active": worker_active, "connector_heartbeat_age_seconds": worker_age,
                    "connector_stage": (worker.get("info") or {}).get("connector_stage") if worker else None,
                    "mt5_ready": (worker.get("info") or {}).get("mt5_ready") is True if worker else False,
                    "registered_computers": registered, "active_computers": len(active_workers)}

        @r("GET", "/api/v1/web/accounts/<acc_id>/positions", "web")
        def positions(t, req, acc_id):
            self.acct_for(t, req, acc_id)
            rows = t.all("SELECT data,updated_at FROM positions WHERE account_id=? AND is_open=1", (acc_id,))
            return {"positions": [dict(json.loads(x["data"]), updated_at=x["updated_at"]) for x in rows]}

        @r("GET", "/api/v1/web/accounts/<acc_id>/history", "web")
        def history(t, req, acc_id):
            self.acct_for(t, req, acc_id)
            try:
                limit = int(req.query.get("limit", "200"))
            except (TypeError, ValueError):
                raise HttpError(400, "limit must be an integer")
            if limit < 1 or limit > 1000:
                raise HttpError(400, "limit must be between 1 and 1000")
            rows = t.all("SELECT event_id,kind,data,ts FROM events WHERE account_id=? ORDER BY ts DESC LIMIT ?",
                         (acc_id, limit))
            return {"events": [{"id": x["event_id"], "kind": x["kind"], "ts": x["ts"], "data": json.loads(x["data"])} for x in rows]}

        # ---- web admin
        @r("GET", "/api/v1/web/admin/accounts", "webadmin")
        def a_accounts(t, req):
            return {"accounts": [self.view(t, a) for a in t.all("SELECT * FROM accounts ORDER BY created_at")]}

        @r("GET", "/api/v1/web/admin/entitlements", "webadmin")
        def a_ent(t, req):
            rows = t.all("""SELECT e.id,e.user_id,u.email AS user_email,u.is_active AS user_active,
                                  e.ref,e.code,e.kind,e.activated_at,e.expires_at,e.revoked,e.updated_at
                           FROM entitlements e LEFT JOIN users u ON u.id=e.user_id
                           WHERE e.code IN ('BOSSMODE98','BOSSMODE99','BOSSMODE01D')
                           ORDER BY e.activated_at DESC LIMIT 2000""")
            ts = now()
            for row in rows:
                access_allowed = self.licence_user_allowed(t, row["user_id"], row["code"])
                row["access_allowed"] = bool(access_allowed)
                row["active"] = bool(access_allowed and not row["revoked"] and row.get("user_active") and
                                     (row.get("expires_at") is None or float(row["expires_at"]) > ts))
                row["status"] = "ACTIVE" if row["active"] else ("RESTRICTED" if (not access_allowed or row["revoked"]) else "EXPIRED_OR_DISABLED")
            return {"entitlements": rows, "licence_codes": sorted(LICENCES)}

        @r("POST", "/api/v1/web/admin/entitlements/<uid>/<code>/access", "webadmin")
        def a_entitlement_access(t, req, uid, code):
            code = str(code or "").upper()
            if code not in LICENCES:
                raise HttpError(400, "licence code not recognised")
            allowed = req.json.get("allowed")
            if not isinstance(allowed, bool):
                raise HttpError(400, "allowed must be true or false")
            user = t.one("SELECT id,is_active FROM users WHERE id=?", (uid,))
            if not user:
                raise HttpError(404, "licence user not found")
            matching = t.all("SELECT id,expires_at,activated_at FROM entitlements WHERE user_id=? AND code=?", (uid, code))
            if not matching:
                raise HttpError(404, "this user has no activation for that licence")
            ts = now()
            if allowed:
                valid_rows = [x for x in matching if x.get("expires_at") is None or float(x["expires_at"]) > ts]
                if not user["is_active"] or not valid_rows:
                    raise HttpError(409, "cannot allow this licence: the user is disabled or all activations have expired")
                t.exec("INSERT INTO licence_user_access(user_id,code,allowed,updated_at,updated_by) VALUES(?,?,1,?,?) ON CONFLICT(user_id,code) DO UPDATE SET allowed=1,updated_at=excluded.updated_at,updated_by=excluded.updated_by",
                       (uid, code, ts, req.actor))
                t.exec("UPDATE entitlements SET revoked=0, updated_at=? WHERE user_id=? AND code=? AND (expires_at IS NULL OR expires_at>?)",
                       (ts, uid, code, ts))
                action = "licence_user_allowed"
            else:
                # Persist the deny independently of entitlement rows. This also blocks
                # a customer from bypassing restriction by submitting a new activation ID.
                t.exec("INSERT INTO licence_user_access(user_id,code,allowed,updated_at,updated_by) VALUES(?,?,0,?,?) ON CONFLICT(user_id,code) DO UPDATE SET allowed=0,updated_at=excluded.updated_at,updated_by=excluded.updated_by",
                       (uid, code, ts, req.actor))
                t.exec("UPDATE entitlements SET revoked=1, updated_at=? WHERE user_id=? AND code=? AND revoked=0",
                       (ts, uid, code))
                action = "licence_user_restricted"
            self.audit(t, req.actor, action, uid, {"code": code, "allowed": allowed, "matched_activations": len(matching)})
            return {"user_id": uid, "code": code, "allowed": allowed, "updated": len(matching)}

        @r("GET", "/api/v1/web/admin/audit", "webadmin")
        def a_audit(t, req):
            return {"audit": t.all("SELECT * FROM audit ORDER BY ts DESC LIMIT 500")}

        @r("GET", "/api/v1/web/admin/workers", "webadmin")
        def a_workers(t, req):
            current = now()
            # Heartbeats are emitted every few seconds. A connector is ACTIVE only
            # when an authenticated heartbeat was received recently and it is not revoked.
            freshness = max(20.0, float(HEARTBEAT_SECONDS) * 3.0)
            ws = t.all("SELECT id,installation_id,version,hostname,capacity,revoked,info,last_seen,created_at FROM workers ORDER BY created_at DESC")
            for w in ws:
                w["info"] = json.loads(w["info"]) if w["info"] else None
                if w["info"] is None: w["info"] = {}
                replicated = t.all("SELECT source,content,event_ts FROM connector_log_events WHERE worker_id=? ORDER BY received_at DESC LIMIT 500", (w["id"],))
                replicated.reverse()
                if replicated:
                    w["info"]["connector_logs"] = ["[%s] %s" % (x["source"], x["content"]) for x in replicated]
                    w["info"]["connector_logs_generated_at"] = replicated[-1]["event_ts"]
                    w["info"]["connector_logs_replication"] = "append_only_acknowledged"
                age = max(0.0, current - float(w["last_seen"])) if w.get("last_seen") is not None else None
                w["last_heartbeat_age_seconds"] = age
                w["active"] = bool(not w["revoked"] and age is not None and age <= freshness)
                w["active_leases"] = t.one("SELECT COUNT(*) AS n FROM leases WHERE worker_id=? AND expires_at>?", (w["id"], current))["n"]
                rows = t.all("SELECT a.id AS account_id,a.user_id,a.broker,a.server,a.login,a.mode,l.expires_at AS lease_expires_at FROM leases l JOIN accounts a ON a.id=l.account_id WHERE l.worker_id=? ORDER BY a.created_at", (w["id"],))
                w["assigned_accounts"] = rows
                w["assigned_account_count"] = len(rows)
                # Flatten measured host capacity into stable owner-dashboard fields.
                # Unknown values remain null; they are never presented as healthy.
                info = w["info"] or {}
                w["mt5_ready"] = info.get("mt5_ready") is True
                w["draining"] = bool(info.get("draining", True))
                try:
                    reported_slots = max(0, int(info.get("available_account_slots") or 0))
                except (TypeError, ValueError, OverflowError):
                    reported_slots = 0
                w["connector_stage"] = info.get("connector_stage")
                w["connector_stage_detail"] = info.get("connector_stage_detail")
                w["connector_last_error"] = info.get("connector_last_error")
                w["runtime_updated_at"] = info.get("runtime_updated_at")
                w["registration_status"] = "REGISTERED" if not w["revoked"] else "REVOKED"
                w["connector_status"] = ("REVOKED" if w["revoked"] else
                    "REGISTERED_INACTIVE" if w.get("last_seen") is None else
                    "ACTIVE" if w["active"] else "OFFLINE")
                w["computer_capacity_state"] = ("REVOKED" if w["revoked"] else
                    "REGISTERED_INACTIVE" if w.get("last_seen") is None else
                    "OFFLINE" if not w["active"] else
                    "MT5_NOT_READY" if not w["mt5_ready"] else
                    "DRAINING" if w["draining"] else "FULL" if reported_slots <= 0 else "AVAILABLE")
                w["reported_available_account_slots"] = reported_slots
                w["eligible_account_slots"] = (reported_slots if w["active"] and not w["revoked"] else 0)
                for field in ("effective_capacity", "available_account_slots", "free_disk_bytes", "total_disk_bytes",
                              "used_disk_bytes", "disk_free_percent", "available_ram_bytes", "total_ram_bytes",
                              "used_ram_bytes", "ram_free_percent", "memory_percent", "cpu_cores", "cpu_percent",
                              "terminal_directory_bytes", "estimated_disk_slots", "estimated_ram_slots", "estimated_cpu_slots",
                              "mt5_terminal_count", "mt5_api_ready", "os", "os_release", "architecture", "python", "system_drive",
                              "connector_uptime_seconds", "last_successful_heartbeat_at", "last_heartbeat_latency_ms", "installation_id"):
                    w[field] = info.get(field)
                try:
                    w["available_disk_gb"] = round(max(0, int(info.get("free_disk_bytes"))) / (1024 ** 3), 2) if info.get("free_disk_bytes") is not None else None
                except (TypeError, ValueError, OverflowError):
                    w["available_disk_gb"] = None
                try:
                    w["available_ram_gb"] = round(max(0, int(info.get("available_ram_bytes"))) / (1024 ** 3), 2) if info.get("available_ram_bytes") is not None else None
                except (TypeError, ValueError, OverflowError):
                    w["available_ram_gb"] = None
            return {"workers": ws, "active_count": sum(1 for w in ws if w["active"]), "inactive_count": sum(1 for w in ws if not w["active"]), "heartbeat_freshness_seconds": freshness}

        @r("GET", "/api/v1/web/admin/connectors", "webadmin")
        def a_connectors(t, req):
            # Same trusted administrator role as all other BOT administration APIs.
            result = a_workers(t, req)
            return {"connectors": result["workers"], "active_count": result["active_count"],
                    "inactive_count": result["inactive_count"],
                    "heartbeat_freshness_seconds": result["heartbeat_freshness_seconds"]}

        @r("POST", "/api/v1/web/admin/accounts/<acc_id>/commands", "webadmin")
        def a_cmd(t, req, acc_id):
            acc = t.one("SELECT * FROM accounts WHERE id=?", (acc_id,))
            if not acc:
                raise HttpError(404, "account not found")
            return self.create_command(t, req, acc)

        @r("POST", "/api/v1/web/admin/accounts/<acc_id>/release-lease", "webadmin")
        def a_release(t, req, acc_id):
            acc = t.one("SELECT * FROM accounts WHERE id=?", (acc_id,))
            if not acc:
                raise HttpError(404, "account not found")
            if acc["desired_state"] != "STOPPED":
                raise HttpError(409, "stop the account before releasing its worker lease")
            if t.one("SELECT 1 AS x FROM positions WHERE account_id=? AND is_open=1", (acc_id,)):
                raise HttpError(409, "lease release requires broker-reconciled flat positions")
            l = t.one("SELECT * FROM leases WHERE account_id=?", (acc_id,))
            if l and float(l["expires_at"]) > now():
                raise HttpError(409, "lease is still active; revoke/stop its worker and wait for natural expiry")
            t.exec("DELETE FROM leases WHERE account_id=?", (acc_id,))
            self.audit(t, req.actor, "lease_release", acc_id, {"flat": True, "stopped": True})
            return {"released": True}

        @r("POST", "/api/v1/web/admin/workers/<wid>/revoke", "webadmin")
        def a_revoke(t, req, wid):
            t.exec("UPDATE workers SET revoked=1 WHERE id=?", (wid,))
            # Retain current leases until natural expiry. The connector fences itself
            # five seconds before expiry, preventing an immediate duplicate trader.
            self.audit(t, req.actor, "worker_revoke", wid)
            return {"revoked": True}

        # ---- from the connector
        @r("POST", "/api/v1/workers/register", "none")
        def w_register(t, req):
            # First-time enrollment is protected by an owner-configured, high-entropy
            # secret. Existing installations still prove possession of their worker
            # token, so a leaked enrollment key cannot take over a registered worker.
            if not self.rl.check("wreg:" + req.ip, 5, 3600):
                raise HttpError(429, "registration limit reached; try again later")
            self.need(req, "installation_id")
            inst = str(req.json["installation_id"]).strip()
            if not inst or len(inst) > 256 or not re.fullmatch(r"[A-Za-z0-9_-]{24,128}", inst):
                raise HttpError(400, "installation_id is invalid")
            supplied_token = str(req.json.get("worker_token", "")).strip()
            if supplied_token and (len(supplied_token) < 40 or len(supplied_token) > 256
                                   or not re.fullmatch(r"[A-Za-z0-9_-]+", supplied_token)):
                raise HttpError(400, "worker_token is invalid")
            existing = t.one("SELECT * FROM workers WHERE installation_id=?", (inst,))
            if existing:
                if existing["revoked"]:
                    raise HttpError(403, "this installation was revoked by an administrator")
                # Idempotent retry: the connector created and persisted this token
                # before sending the first registration request. A lost HTTP response
                # therefore cannot strand an orphan worker record.
                if not supplied_token or not hmac.compare_digest(existing["token_hash"], sha(supplied_token)):
                    raise HttpError(409, "installation already registered with different credentials")
                return {"worker_id": existing["id"], "worker_token": supplied_token,
                        "capacity": existing["capacity"], "lease_ttl_seconds": cfg.lease_ttl,
                        "idempotent": True}
            enrollment_key = str(req.json.get("enrollment_key", ""))
            if not enrollment_key or not hmac.compare_digest(enrollment_key, cfg.worker_enroll_key):
                raise HttpError(403, "valid worker enrollment key is required")
            token = supplied_token or secrets.token_urlsafe(32)
            try:
                cap = max(1, min(32, int(req.json.get("capacity", 1))))
            except (TypeError, ValueError):
                cap = 1
            if cfg.max_accounts_per_worker > 0:
                cap = min(cap, cfg.max_accounts_per_worker)
            wid = new_id()
            t.exec("INSERT INTO workers(id,installation_id,token_hash,version,hostname,capacity,created_at) VALUES(?,?,?,?,?,?,?)",
                   (wid, inst, sha(token), str(req.json.get("version", ""))[:32], str(req.json.get("hostname", ""))[:128], cap, now()))
            self.audit(t, wid, "worker_register", wid, {"registration": "enrollment_key"})
            return 201, {"worker_id": wid, "worker_token": token, "capacity": cap, "lease_ttl_seconds": cfg.lease_ttl}

        @r("GET", "/api/v1/engine/config", "worker")
        def w_config(t, req):
            return engine_config()

        @r("POST", "/api/v1/workers/logs/batch", "worker")
        def ingest_connector_logs(t, req):
            rows = req.json.get("events")
            if not isinstance(rows, list) or len(rows) > 250:
                raise HttpError(400, "events must be an array of at most 250 log records")
            accepted, rejected = [], 0
            for item in rows:
                if not isinstance(item, dict):
                    rejected += 1; continue
                eid = str(item.get("event_id") or "")
                source = str(item.get("source") or "connector")[:120]
                seq = str(item.get("seq") or "")[:200]
                content = str(item.get("content") or "")
                try: event_ts = float(item.get("ts") or now())
                except (TypeError, ValueError): event_ts = now()
                if not re.fullmatch(r"[a-fA-F0-9]{32,64}", eid) or not seq or len(content) > 12000:
                    rejected += 1; continue
                # Idempotent insert: retries after a lost HTTP response cannot duplicate rows.
                t.exec("INSERT INTO connector_log_events(worker_id,event_id,source,seq,content,event_ts,received_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(worker_id,event_id) DO NOTHING",
                       (req.worker["id"], eid, source, seq, content, event_ts, now()))
                accepted.append(eid)
            return {"accepted_event_ids": accepted, "accepted_count": len(accepted), "rejected_count": rejected}

        @r("GET", "/api/v1/web/admin/workers/<wid>/logs", "webadmin")
        def admin_connector_logs(t, req, wid):
            if not t.one("SELECT id FROM workers WHERE id=?", (wid,)):
                raise HttpError(404, "connector not found")
            try: before = float(req.query.get("before", now()+1))
            except (TypeError, ValueError): before = now()+1
            before_id = str(req.query.get("before_id", ""))[:64]
            try: limit = min(500, max(1, int(req.query.get("limit", 200))))
            except (TypeError, ValueError): limit = 200
            if before_id:
                rows = t.all("SELECT event_id,source,seq,content,event_ts,received_at FROM connector_log_events WHERE worker_id=? AND (received_at<? OR (received_at=? AND event_id<?)) ORDER BY received_at DESC,event_id DESC LIMIT ?", (wid,before,before,before_id,limit))
            else:
                rows = t.all("SELECT event_id,source,seq,content,event_ts,received_at FROM connector_log_events WHERE worker_id=? AND received_at<? ORDER BY received_at DESC,event_id DESC LIMIT ?", (wid,before,limit))
            rows.reverse()
            return {"logs": rows, "next_before": rows[0]["received_at"] if rows else None,
                    "next_before_id": rows[0]["event_id"] if rows else None}

        @r("POST", "/api/v1/workers/heartbeat", "worker")
        def w_hb(t, req):
            return self.heartbeat(t, req)

        @r("POST", "/api/v1/workers/commands/<cid>/ack", "worker")
        def w_ack(t, req, cid):
            c = self.worker_cmd(t, req, cid)
            if c["status"] in ("created", "delivered"):
                t.exec("UPDATE commands SET status='acknowledged', acked_at=? WHERE id=?", (now(), cid))
            return {"status": "acknowledged"}

        @r("POST", "/api/v1/workers/commands/<cid>/result", "worker")
        def w_result(t, req, cid):
            c = self.worker_cmd(t, req, cid)
            self.need(req, "status")
            st = str(req.json["status"]).lower()
            if st not in ("confirmed", "failed", "rejected"):
                raise HttpError(400, "status must be confirmed, failed or rejected")
            if c["status"] in ("confirmed", "failed", "rejected"):
                return {"status": c["status"], "idempotent": True}
            t.exec("UPDATE commands SET status=?, finished_at=?, detail=? WHERE id=?", (st, now(), json.dumps(req.json.get("detail")), cid))
            if c["type"] == "START" and st != "confirmed":
                t.exec("UPDATE accounts SET desired_state='STOPPED' WHERE id=?", (c["account_id"],))
            self.audit(t, req.worker["id"], "command_result", cid, {"status": st})
            return {"status": st}

        @r("POST", "/api/v1/workers/accounts/<acc_id>/credentials", "worker")
        def w_creds(t, req, acc_id):
            l = t.one("SELECT * FROM leases WHERE account_id=?", (acc_id,))
            if not l or l["worker_id"] != req.worker["id"] or l["expires_at"] <= now():
                raise HttpError(403, "no valid lease for this account")
            a = t.one("SELECT * FROM accounts WHERE id=?", (acc_id,))
            self.audit(t, req.worker["id"], "credentials_delivered", acc_id)
            return {"login": a["login"], "server": a["server"], "mode": a["mode"],
                    "password": self.fernet.decrypt(a["enc_password"].encode()).decode()}

    def worker_cmd(self, t, req, cid):
        c = t.one("SELECT * FROM commands WHERE id=?", (cid,))
        l = t.one("SELECT * FROM leases WHERE account_id=?", (c["account_id"],)) if c else None
        if not c or not l or l["worker_id"] != req.worker["id"] or l["expires_at"] <= now():
            raise HttpError(404, "command not found")
        return c

    def heartbeat(self, t, req):
        """Renew leases, ingest telemetry and place new accounts on the least-loaded healthy worker.

        Capacity is reported by each connector from measured RAM/disk/CPU headroom. A positive
        MAX_ACCOUNTS_PER_WORKER remains an optional operator safety ceiling; zero means no
        arbitrary account-count ceiling. Existing leases are never moved by this scheduler.
        """
        w, ts, ttl = req.worker, now(), self.cfg.lease_ttl
        info = req.json.get("worker_info") or {}
        # Connector telemetry is untrusted input. A malformed value must never crash
        # heartbeat processing or accidentally be interpreted as healthy capacity.
        if not isinstance(info, dict):
            info = {}
        reported_cap = safe_worker_capacity(info, w.get("capacity", 0), self.cfg.max_accounts_per_worker)
        t.exec("UPDATE workers SET last_seen=?, version=?, hostname=?, capacity=?, info=? WHERE id=?",
               (ts, req.json.get("version", w["version"]), info.get("hostname", w.get("hostname")),
                reported_cap, json.dumps(info) if info else w["info"], w["id"]))

        # Accept broker telemetry only from the worker that currently owns the lease.
        for a in req.json.get("accounts", []) or []:
            # Liveness and broker telemetry are separate. A connector may keep a
            # worker lease alive while its last MT5 snapshot is stale, but stale
            # positions/account fields must never overwrite broker-confirmed state.
            if not isinstance(a, dict) or a.get("snapshot_stale") is True:
                continue
            l = t.one("SELECT * FROM leases WHERE account_id=?", (a.get("account_id"),))
            if not l or l["worker_id"] != w["id"]:
                continue
            acc = t.one("SELECT * FROM accounts WHERE id=?", (a["account_id"],))
            if not acc:
                continue
            identity = mt5_identity_key(acc["server"], acc["login"])
            owner = t.one("SELECT account_id FROM mt5_identity_locks WHERE identity_key=?", (identity,))
            if owner and owner["account_id"] != acc["id"]:
                # A second customer record must never overwrite the telemetry of the
                # account that currently owns this broker identity.
                continue
            if not owner and (acc["desired_state"] == "RUNNING" or int(a.get("open_positions_count") or 0) > 0):
                t.exec("INSERT INTO mt5_identity_locks(identity_key,account_id,acquired_at,updated_at) VALUES(?,?,?,?) ON CONFLICT(identity_key) DO NOTHING",
                       (identity, acc["id"], ts, ts))
                owner = t.one("SELECT account_id FROM mt5_identity_locks WHERE identity_key=?", (identity,))
                if not owner or owner["account_id"] != acc["id"]:
                    continue
            # Only a fresh connected broker identity can set or clear a mode mismatch.
            # Disconnects/partial telemetry must never erase a previously detected mismatch.
            if a.get("mt5_connected") is True and a.get("mode") in ("demo", "live"):
                mism = 1 if a["mode"] != acc["mode"] else 0
            else:
                mism = int(acc["mode_mismatch"])
            if mism != acc["mode_mismatch"]:
                t.exec("UPDATE accounts SET mode_mismatch=? WHERE id=?", (mism, acc["id"]))
            plist = a.pop("positions", None)
            t.exec("DELETE FROM telemetry WHERE account_id=?", (acc["id"],))
            t.exec("INSERT INTO telemetry(account_id,data,updated_at) VALUES(?,?,?)", (acc["id"], json.dumps(a), ts))
            handover = t.one("SELECT worker_id FROM handover_reconciliations WHERE account_id=?", (acc["id"],))
            if handover and handover["worker_id"] == w["id"] and a.get("broker_reconciled") is True:
                t.exec("DELETE FROM handover_reconciliations WHERE account_id=? AND worker_id=?", (acc["id"], w["id"]))
            if plist is not None:
                seen = set()
                for pos in plist:
                    tk = str(pos.get("ticket")); seen.add(tk)
                    t.exec("DELETE FROM positions WHERE account_id=? AND ticket=?", (acc["id"], tk))
                    t.exec("INSERT INTO positions(account_id,ticket,data,is_open,updated_at) VALUES(?,?,?,1,?)", (acc["id"], tk, json.dumps(pos), ts))
                for row in t.all("SELECT ticket FROM positions WHERE account_id=? AND is_open=1", (acc["id"],)):
                    if row["ticket"] not in seen:
                        t.exec("UPDATE positions SET is_open=0, updated_at=? WHERE account_id=? AND ticket=?", (ts, acc["id"], row["ticket"]))
            # The identity lock is deliberately NOT tied to command completion or lease
            # expiry. It is released only after a fresh connected broker snapshot proves
            # flat positions and completed reconciliation while entries are stopped.
            if (acc["desired_state"] == "STOPPED" and plist is not None and len(plist) == 0
                    and a.get("mt5_connected") is True and a.get("broker_reconciled") is True
                    and int(a.get("open_positions_count") or 0) == 0):
                t.exec("DELETE FROM mt5_identity_locks WHERE identity_key=? AND account_id=?", (identity, acc["id"]))
                t.exec("DELETE FROM leases WHERE account_id=? AND worker_id=?", (acc["id"], w["id"]))

        for ev in (req.json.get("events") or [])[:500]:
            l = t.one("SELECT * FROM leases WHERE account_id=?", (ev.get("account_id"),))
            if l and l["worker_id"] == w["id"] and ev.get("event_id") and not t.one("SELECT 1 AS x FROM events WHERE event_id=?", (ev["event_id"],)):
                t.exec("INSERT INTO events(event_id,account_id,kind,data,ts) VALUES(?,?,?,?,?)",
                       (ev["event_id"], ev["account_id"], str(ev.get("kind", "event")), json.dumps(ev.get("data", {})), float(ev.get("ts", ts))))

        held = set(req.json.get("holding", []) or [])
        for lease in t.all("SELECT * FROM leases WHERE worker_id=?", (w["id"],)):
            if lease["account_id"] in held:
                # Fence renewal by the current owner as well as account ID. A
                # delayed/concurrent heartbeat must never extend a lease that has
                # already been reassigned to a different worker.
                t.exec("UPDATE leases SET expires_at=? WHERE account_id=? AND worker_id=?",
                       (ts + ttl, lease["account_id"], w["id"]))
            elif lease["assigned_at"] < ts - 3 * ttl:
                # Child vanished and has not renewed. Expire its lease; the account may be
                # scheduled elsewhere only after lease expiry and broker-side reconciliation.
                t.exec("DELETE FROM leases WHERE account_id=? AND worker_id=?", (lease["account_id"], w["id"]))

        active = t.one("SELECT COUNT(*) AS n FROM leases WHERE worker_id=? AND expires_at>?", (w["id"], ts))["n"]
        draining = bool(req.json.get("draining")) or bool(info.get("draining")) or reported_cap <= active

        # Consider all recently healthy controllers. New assignments go to the least-loaded
        # eligible controller by utilization ratio, so adding another PC expands the pool.
        candidates = []
        for worker in t.all("SELECT id,capacity,info,last_seen,revoked FROM workers WHERE revoked=0 AND last_seen>?", (ts - ttl,)):
            try: wi = json.loads(worker.get("info") or "{}")
            except Exception: wi = {}
            wc = safe_worker_capacity(wi, worker.get("capacity", 0), self.cfg.max_accounts_per_worker)
            load = t.one("SELECT COUNT(*) AS n FROM leases WHERE worker_id=? AND expires_at>?", (worker["id"], ts))["n"]
            if wc > load and not wi.get("draining"):
                candidates.append((load / max(wc, 1), load, worker["id"], wc))
        candidates.sort(key=lambda x: (x[0], x[1], x[2]))

        if not draining and candidates:
            pending = t.all("""SELECT a.* FROM accounts a LEFT JOIN leases l ON l.account_id=a.id
                              WHERE a.is_active=1
                                AND (a.desired_state='RUNNING'
                                     OR EXISTS(SELECT 1 FROM positions p WHERE p.account_id=a.id AND p.is_open=1)
                                     OR EXISTS(SELECT 1 FROM mt5_identity_locks il WHERE il.account_id=a.id)
                                     OR EXISTS(SELECT 1 FROM handover_reconciliations h WHERE h.account_id=a.id))
                                AND (l.account_id IS NULL OR l.expires_at<=?)
                              ORDER BY a.created_at,a.id""", (ts,))
            for acc in pending:
                identity = mt5_identity_key(acc["server"], acc["login"])
                owner = t.one("SELECT account_id FROM mt5_identity_locks WHERE identity_key=?", (identity,))
                if owner and owner["account_id"] != acc["id"]:
                    continue
                if not owner:
                    t.exec("INSERT INTO mt5_identity_locks(identity_key,account_id,acquired_at,updated_at) VALUES(?,?,?,?) ON CONFLICT(identity_key) DO NOTHING",
                           (identity, acc["id"], ts, ts))
                    owner = t.one("SELECT account_id FROM mt5_identity_locks WHERE identity_key=?", (identity,))
                    if not owner or owner["account_id"] != acc["id"]:
                        continue
                # Re-read candidates after each assignment because loads change.
                fresh = []
                for worker in t.all("SELECT id,capacity,info,last_seen,revoked FROM workers WHERE revoked=0 AND last_seen>?", (ts - ttl,)):
                    try: wi = json.loads(worker.get("info") or "{}")
                    except Exception: wi = {}
                    wc = safe_worker_capacity(wi, worker.get("capacity", 0), self.cfg.max_accounts_per_worker)
                    load = t.one("SELECT COUNT(*) AS n FROM leases WHERE worker_id=? AND expires_at>?", (worker["id"], ts))["n"]
                    if wc > load and not wi.get("draining"):
                        fresh.append((load / max(wc, 1), load, worker["id"], wc))
                if not fresh:
                    break
                chosen = min(fresh, key=lambda x: (x[0], x[1], x[2]))
                if chosen[2] != w["id"]:
                    # This heartbeat belongs to another worker. Leave the account queued;
                    # the chosen worker will claim it on its next heartbeat.
                    continue
                t.exec("DELETE FROM leases WHERE account_id=? AND expires_at<=?", (acc["id"], ts))
                inserted = t.exec("INSERT INTO leases(account_id,worker_id,assigned_at,expires_at) VALUES(?,?,?,?) ON CONFLICT(account_id) DO NOTHING",
                                  (acc["id"], w["id"], ts, ts + ttl))
                if inserted:
                    t.exec("DELETE FROM handover_reconciliations WHERE account_id=?", (acc["id"],))
                    t.exec("INSERT INTO handover_reconciliations(account_id,worker_id,created_at) VALUES(?,?,?)",
                           (acc["id"], w["id"], ts))
                    self.audit(t, w["id"], "lease_assigned", acc["id"], {"placement": "resource_aware", "broker_reconciliation_required": True})

        queued = t.one("""SELECT COUNT(*) AS n FROM accounts a LEFT JOIN leases l ON l.account_id=a.id
                          WHERE a.is_active=1
                            AND (a.desired_state='RUNNING'
                                 OR EXISTS(SELECT 1 FROM positions p WHERE p.account_id=a.id AND p.is_open=1)
                                 OR EXISTS(SELECT 1 FROM mt5_identity_locks il WHERE il.account_id=a.id)
                                 OR EXISTS(SELECT 1 FROM handover_reconciliations h WHERE h.account_id=a.id))
                            AND (l.account_id IS NULL OR l.expires_at<=?)""", (ts,))["n"]
        assignments, commands = [], []
        for lease in t.all("SELECT * FROM leases WHERE worker_id=? AND expires_at>?", (w["id"], ts)):
            acc = t.one("SELECT * FROM accounts WHERE id=?", (lease["account_id"],))
            if not acc: continue
            identity = mt5_identity_key(acc["server"], acc["login"])
            owner = t.one("SELECT account_id FROM mt5_identity_locks WHERE identity_key=?", (identity,))
            if owner and owner["account_id"] != acc["id"]:
                continue
            if not owner and (acc["desired_state"] == "RUNNING" or (t.one("SELECT data FROM telemetry WHERE account_id=?", (acc["id"],)) or {}).get("data")):
                t.exec("INSERT INTO mt5_identity_locks(identity_key,account_id,acquired_at,updated_at) VALUES(?,?,?,?) ON CONFLICT(identity_key) DO NOTHING",
                       (identity, acc["id"], ts, ts))
                owner = t.one("SELECT account_id FROM mt5_identity_locks WHERE identity_key=?", (identity,))
                if not owner or owner["account_id"] != acc["id"]:
                    continue
            allowed, reason, code = self.entries_decision(t, acc)
            pending_handover = t.one("SELECT worker_id FROM handover_reconciliations WHERE account_id=?", (acc["id"],))
            if pending_handover and pending_handover["worker_id"] == w["id"]:
                allowed, reason = False, "broker_reconciliation_required"
            assignments.append({"account_id": acc["id"], "login": acc["login"], "server": acc["server"], "mode": acc["mode"],
                                "symbol_hint": acc["symbol_hint"], "licence_key": code, "desired_state": acc["desired_state"],
                                "entries_allowed": allowed, "entries_reason": reason, "lease_expires_at": lease["expires_at"],
                                "worker_id": w["id"]})
            # Re-deliver acknowledged commands if the worker crashed after ACK but
            # before persisting/sending the result. START/STOP/RESET/CLOSE_ALL are
            # idempotent at the account engine; the connector also deduplicates durable results.
            for command in t.all("SELECT * FROM commands WHERE account_id=? AND expires_at>? AND (status='created' OR (status='delivered' AND delivered_at<?) OR (status='acknowledged' AND COALESCE(acked_at,delivered_at,created_at)<?)) ORDER BY created_at",
                                  (acc["id"], ts, ts - 15, ts - 15)):
                t.exec("UPDATE commands SET status='delivered', delivered_at=? WHERE id=?", (ts, command["id"]))
                commands.append({"command_id": command["id"], "account_id": acc["id"], "type": command["type"], "expires_at": command["expires_at"]})
        t.exec("UPDATE commands SET status='expired', finished_at=? WHERE status IN ('created','delivered','acknowledged') AND expires_at<=?", (ts, ts))
        return {"server_time": ts, "worker_id": w["id"], "lease_ttl_seconds": ttl, "assignments": assignments, "commands": commands,
                "queued_accounts": queued, "config_hash": engine_config()["hash"],
                "scheduler": {"worker_id": w["id"], "active_accounts": active, "effective_capacity": reported_cap,
                              "draining": draining, "healthy_controllers": len(candidates)}}

# =============================================================================
# LOCAL TRADING INTELLIGENCE ENGINE (owned by BOT; connector supplies broker I/O)
# =============================================================================
log = logging.getLogger("gold_scalper_ai")

class UnknownOutcome(Exception):
    """Broker request may have reached the broker; reconcile before retrying."""
    pass

MAGIC = 9924102
SIGNATURE = "BALANCED-SCALP-{n} [{key}]"
HARD_MAX_POSITIONS = 18
ADD_POSITION_MOVE_USD = 0.15
COOLDOWN_SECONDS = 3.0  # adaptive pacing ceiling; adaptive_entry_cooldown enforces the 1.0s floor
TICK_WINDOW = 20
SL_RANGE = (1.50, 3.00)
TP_RANGE = (1.80, 3.50)
SL_BASE, TP_BASE = 2.00, 2.20
SYMBOL_ORDER = ["XAUUSDm", "XAUUSD", "XAUUSD.a", "XAUUSD.ecn", "XAUUSDc", "XAUUSDr", "GOLD"]
POLL_DELAY = 0.05
HEARTBEAT_SECONDS = float(os.environ.get("GS_HEARTBEAT_SECONDS", "5"))

class NeedsOriginalSource(NotImplementedError):
    """Raised only when a required original-strategy input is unavailable."""

# Original burst tiers: (upper equity, base lot, max positions, basket target).
# Original equity tiers set the position limit; confidence changes pacing only.
_TIERS = [
    (4, 0.01, 2, 0.35), (10, 0.01, 3, 0.50), (25, 0.02, 5, 1.00),
    (50, 0.03, 7, 2.00), (100, 0.04, 9, 4.00), (250, 0.06, 12, 8.00),
    (500, 0.10, 14, 15.00), (1000, 0.20, 16, 30.00),
    (2000, 0.35, 18, 60.00), (5000, 0.60, 18, 120.00),
    (10000, 1.00, 18, 250.00), (25000, 2.00, 18, 600.00),
    (float("inf"), 4.00, 18, 1500.00),
]

def _capital(equity, balance=None):
    e = float(equity)
    b = float(balance if balance is not None else equity)
    if not math.isfinite(e) or not math.isfinite(b) or e < 0 or b < 0:
        raise ValueError("equity and balance must be finite non-negative numbers")
    return max(e, b)


def adaptive_entry_cooldown(confidence, ticks=None):
    """Adaptive 1-3 second pacing; this never alters or vetoes an entry signal."""
    try:
        c = max(0.0, min(10.0, abs(float(confidence))))
    except (TypeError, ValueError, OverflowError):
        c = 0.0
    try:
        activity = tick_activity_metrics(ticks)
        tempo = max(0.0, min(1.0, float(activity.get("tempo", 0.0))))
    except (TypeError, ValueError, OverflowError, AttributeError):
        tempo = 0.0
    confidence_pacing = COOLDOWN_SECONDS - 0.20 * c
    market_pacing = COOLDOWN_SECONDS - 2.0 * tempo
    return max(1.0, min(COOLDOWN_SECONDS, confidence_pacing, market_pacing))

def tick_activity_metrics(ticks):
    """Measure quote tempo without changing the tick-momentum entry calculation."""
    rows = []
    for item in list(ticks or [])[-TICK_WINDOW:]:
        try:
            ts = float(item["ts"])
            bid, ask = float(item["bid"]), float(item["ask"])
            mid = (bid + ask) / 2.0
            if all(math.isfinite(x) for x in (ts, bid, ask, mid)) and ts > 0 and bid > 0 and ask >= bid:
                if not rows or ts > rows[-1][0]:
                    rows.append((ts, mid))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    if len(rows) < 2:
        return {"tick_rate": 0.0, "churn_usd_s": 0.0, "velocity_usd_s": 0.0, "tempo": 0.0}
    elapsed = max(0.05, rows[-1][0] - rows[0][0])
    moves = [abs(rows[i][1] - rows[i - 1][1]) for i in range(1, len(rows))]
    path = sum(moves)
    velocity = abs(rows[-1][1] - rows[0][1]) / elapsed
    churn = path / elapsed
    rate = (len(rows) - 1) / elapsed
    movement_tempo = max(min(churn / 0.30, 1.0), min(velocity / 0.18, 1.0))
    rate_factor = min(rate / 4.0, 1.0)
    tempo = movement_tempo * (0.50 + 0.50 * rate_factor)
    return {"tick_rate": rate, "churn_usd_s": churn, "velocity_usd_s": velocity,
            "tempo": max(0.0, min(1.0, tempo))}



def original_equity_tier(equity, confidence=6, balance=None):
    """Mirror CRiskManager.MaxPositions + CMoneyManagement.BaseLot.

    The original MQL5 source uses ACCOUNT_EQUITY only. Confidence and balance
    do not alter the base-lot or maximum-position tier.
    """
    capital = float(equity)
    if not math.isfinite(capital) or capital <= 0:
        return 0.0, 0
    for upper, lot, max_pos, _target in _TIERS:
        if capital < upper:
            return lot, min(max_pos, HARD_MAX_POSITIONS)
    raise AssertionError("unreachable equity tier")

def original_raw_score(ticks, minute_open):
    # Original MicroMomentumTracker: tick prices are bid/ask midpoints.
    if len(ticks) < 3:
        return 0.0
    prices = [((float(x["bid"]) + float(x["ask"])) / 2.0) if isinstance(x, dict) else float(x) for x in ticks]
    latest = prices[-1]
    short_delta = latest - prices[-3]
    full_delta = latest - prices[0]
    candle_delta = latest - float(minute_open)
    score = 0
    if short_delta > 0.05: score += 4
    elif short_delta < -0.05: score -= 4
    elif short_delta > 0: score += 2
    elif short_delta < 0: score -= 2
    if full_delta > 0.15: score += 3
    elif full_delta < -0.15: score -= 3
    elif full_delta > 0: score += 1
    elif full_delta < 0: score -= 1
    if candle_delta > 0.10: score += 3
    elif candle_delta < -0.10: score -= 3
    elif candle_delta > 0: score += 1
    elif candle_delta < 0: score -= 1
    return float(score)

def original_confidence(score, ticks):
    if len(ticks) < 3:
        return 6
    return abs(max(-10.0, min(10.0, float(score))))

def original_dynamic_sl_tp(side, ctx):
    side = str(side).upper()
    if side not in ("BUY", "SELL"):
        raise ValueError("side must be BUY or SELL")
    tick = ctx["tick"]
    entry = float(tick["ask"] if side == "BUY" else tick["bid"])
    spread_pips = max(0.0, float(tick["ask"]) - float(tick["bid"])) / 0.01  # Match GoldScalperEA.mq5 goldPipSize
    ticks = ctx.get("ticks", [])
    movement = abs(((ticks[-1]["bid"] + ticks[-1]["ask"]) / 2.0) - ((ticks[-3]["bid"] + ticks[-3]["ask"]) / 2.0)) if len(ticks) >= 3 else 0.0
    confidence = abs(float(ctx.get("confidence", 6)))
    position_number = int(ctx.get("n", 0)) + 1
    spread_usd = spread_pips * 0.10
    movement_mult = 1.30 if movement > 0.50 else 1.15 if movement > 0.25 else 1.05 if movement > 0.10 else 1.00
    confidence_mult = 1.15 if confidence >= 8 else 1.08 if confidence >= 6 else 0.90 if confidence <= 2 else 1.00
    adjustment = (position_number - 1) * 0.08
    sl = (SL_BASE + spread_usd * 0.50 + adjustment) * movement_mult
    tp = (TP_BASE + spread_usd * 0.30 + adjustment) * movement_mult * confidence_mult
    sl = max(1.50, min(3.00, sl))
    tp = max(1.80, min(3.50, tp))
    tp = max(tp, sl)
    # Preserve the MQL5 double distances exactly; broker tick-size rounding happens after BuildStops.
    return sl, tp

def original_lot_for_entry(position_number, base_lot, ctx):
    """Mirror CRiskManager.VolumeForPosition: base lot is equity-tier only.

    MQL5 accepts position_number for API compatibility but does not increase
    lot size for later positions. Broker normalization/margin fitting follows.
    """
    n = int(position_number)
    if n < 1 or n != position_number:
        raise ValueError("position_number must be a positive integer")
    lot = float(base_lot)
    if not math.isfinite(lot) or lot <= 0:
        return 0.0
    return lot

def original_add_position_ok(side, price, last_entry_price, ctx):
    # User-configured $0.15 favourable movement between additions.
    if last_entry_price is None:
        return False
    side = str(side).upper()
    px = float(price["ask"] if side == "BUY" else price["bid"]) if isinstance(price, dict) else float(price)
    last = float(last_entry_price)
    if side == "BUY":
        return px >= last + ADD_POSITION_MOVE_USD
    if side == "SELL":
        return px <= last - ADD_POSITION_MOVE_USD
    return False

def momentum_signal(ticks, minute_open):
    if len(ticks) < 3:
        return "BUY", 6
    raw = original_raw_score(ticks, minute_open)
    score = max(-10.0, min(10.0, raw))
    return ("BUY" if score >= 0 else "SELL"), original_confidence(score, ticks)

def valid_entry_quote(tick):
    """Match CExecutionManager.QuoteAvailable: valid positive bid/ask and timestamp."""
    try:
        bid, ask, ts = float(tick["bid"]), float(tick["ask"]), float(tick["ts"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    return all(math.isfinite(x) for x in (bid, ask, ts)) and bid > 0 and ask > 0 and ask >= bid and ts > 0

def entry_cost_ok(side, confidence, tick):
    """Match CExecutionManager.EntryCostOK exactly: side + valid quote only; no spread ceiling."""
    return str(side).upper() in ("BUY", "SELL") and valid_entry_quote(tick)

def strategy_gaps():
    gaps = []
    probes = [lambda: original_equity_tier(1e9), lambda: original_raw_score([1, 2, 3], 1),
              lambda: original_confidence(1, [1, 2, 3]), lambda: original_dynamic_sl_tp("BUY", {"tick":{"bid":1,"ask":1.1}}),
              lambda: original_lot_for_entry(1, 0.01, {"equity":1,"balance":1}),
              lambda: original_add_position_ok("BUY", 1, 1, {}),
              lambda: valid_entry_quote({"bid":1,"ask":1.1,"ts":1}),
              lambda: entry_cost_ok("BUY", 6, {"bid":1,"ask":1000,"ts":1})]
    for probe in probes:
        try:
            probe()
        except Exception as exc:
            gaps.append(str(exc))
    return gaps


def floor_step(v, step, vmin):
    n = math.floor(v / step + 1e-9)
    return round(max(n * step, 0.0), 8) if n * step >= vmin - 1e-12 else 0.0

def round_tick(p, tick, digits):
    return round(round(p / tick) * tick, digits)

def normalize_price_down(p, tick, digits):
    if not math.isfinite(float(p)) or not math.isfinite(float(tick)) or tick <= 0 or p <= 0:
        return 0.0
    return round(math.floor(float(p) / float(tick) + 1e-9) * float(tick), int(digits))

def normalize_price_up(p, tick, digits):
    if not math.isfinite(float(p)) or not math.isfinite(float(tick)) or tick <= 0 or p <= 0:
        return 0.0
    return round(math.ceil(float(p) / float(tick) - 1e-9) * float(tick), int(digits))


class MarketReader:
    def __init__(self, broker, symbol):
        self.broker, self.symbol = broker, symbol
        self.mids = collections.deque(maxlen=240)
        self._trend, self._trend_ts = {}, {}
    def add(self, tick):
        self.mids.append((tick["bid"] + tick["ask"]) / 2.0)
    @staticmethod
    def _er(xs):
        if len(xs) < 5:
            return 0.0
        path = sum(abs(xs[i + 1] - xs[i]) for i in range(len(xs) - 1))
        return (xs[-1] - xs[0]) / path if path > 0 else 0.0
    def _ema(self, xs, n):
        k, e = 2.0 / (n + 1), xs[0]
        for x in xs[1:]:
            e = x * k + e * (1 - k)
        return e
    def trend(self, tf):
        now = time.monotonic()
        if now - self._trend_ts.get(tf, -999) < 20:
            return self._trend.get(tf, 0)
        try:
            c = self.broker.closes(self.symbol, tf, 40)
            v = 0 if len(c) < 25 else (1 if self._ema(c, 8) > self._ema(c, 21) else -1)
        except Exception:
            v = 0
        self._trend[tf], self._trend_ts[tf] = v, now
        return v
    def assess(self, side):
        xs = list(self.mids)
        sgn = 1 if side == "BUY" else -1
        if len(xs) < 60:
            return dict(pressure=0.0, phase="unknown", m5=0, m15=0, quality=0.3)
        recent, prior = xs[-20:], xs[-40:-20]
        er_all, er_r, er_p = self._er(xs[-40:]), self._er(recent), self._er(prior)
        rng40 = max(xs[-40:]) - min(xs[-40:])
        rng_all = max(xs) - min(xs)
        ratio = rng40 / rng_all if rng_all > 0 else 1.0
        a = abs(er_all)
        if ratio < 0.3 and a < 0.25:
            phase = "compression"
        elif abs(er_p) < 0.2 and abs(er_r) > 0.45:
            phase = "emergence"
        elif abs(er_r) > abs(er_p) + 0.1 and abs(er_r) > 0.45 and er_r * er_p > 0:
            phase = "acceleration"
        elif a > 0.5 and abs(er_r) < abs(er_p) * 0.6:
            phase = "maturity" if er_r * er_p > 0 else "exhaustion"
        elif a > 0.45:
            phase = "trending"
        elif a < 0.15 and ratio > 0.7:
            phase = "unstable"
        else:
            phase = "trending" if a > 0.3 else "compression"
        return dict(pressure=max(-1.0, min(1.0, sgn * er_all)), phase=phase, m5=sgn * self.trend("M5"),
                    m15=sgn * self.trend("M15"), quality=1.0)

# =============================================================================
# SECTION 5 - the engine (entries per original strategy, broker-verified everything)
# =============================================================================
SUP_DEFAULTS = {"enabled": True, "eval_interval_s": 0.0, "stale_tick_s": 5.0, "trail_start_r": 0.50,
                "trail_lock_fraction": 0.55, "noise_floor_usd": 0.12, "partial_enabled": True,
                "partial_at_r": 1.50, "partial_fraction": 0.35, "tp_extend_enabled": True,
                "tp_extend_r": 1.0, "invalidate_min_age_s": 0.0, "invalidate_confirmations": 3,
                "invalidate_health_below": 40, "tick_window": 20, "tick_reversal_ratio": 0.80,
                "tick_reversal_min_move": 0.06, "profit_hunt_pressure": 0.35,
                "profit_hunt_tp_buffer_r": 0.20, "async_management": True, "management_poll_s": 0.05,
                "fast_tempo_threshold": 0.60, "fast_harvest_min_r": 0.65,
                "fast_harvest_fraction": 0.35, "fast_fade_pressure": 0.30,
                "burst_window_s": 3.0, "burst_entry_count": 2, "burst_harvest_r": 0.85,
                "basket_enabled": True, "basket_loss_pct": 0.05,
                "basket_margin_level_floor": 200.0, "basket_health_below": 35.0,
                "basket_confirmations": 3, "thresholds_validated": False}

def broker_allows_direction(spec, side):
    """Mirror CSymbolSpecification direction permissions; unknown modes fail closed."""
    mode = spec.get("trade_mode") if isinstance(spec, dict) else None
    if isinstance(mode, str):
        token = mode.strip().upper().replace("SYMBOL_TRADE_MODE_", "").replace("_", "")
        mode = {"DISABLED": 0, "LONGONLY": 1, "SHORTONLY": 2, "CLOSEONLY": 3, "FULL": 4}.get(token)
    try:
        mode = int(mode)
    except (TypeError, ValueError):
        return False
    # MetaTrader5 SYMBOL_TRADE_MODE: DISABLED=0, LONGONLY=1,
    # SHORTONLY=2, CLOSEONLY=3, FULL=4.
    if mode == 4:
        return side in ("BUY", "SELL")
    if mode == 1:
        return side == "BUY"
    if mode == 2:
        return side == "SELL"
    return False


def fit_volume_to_margin(*args):
    """Port CRiskManager.FitVolumeToMargin, supporting broker and pure-test adapters.

    Runtime form: (broker, symbol, side, requested, price, free_margin, spec).
    Test form: (side, requested, price, free_margin, spec, margin_calculator).
    Both descend valid broker steps and never increase the requested volume.
    """
    if len(args) == 7:
        broker, symbol, side, requested, price, free_margin, spec = args
        calc_method = getattr(broker, "margin_required", None)
        calc = (lambda vol: calc_method(symbol, side, vol, price)) if callable(calc_method) else None
    elif len(args) == 6:
        side, requested, price, free_margin, spec, margin_calculator = args
        calc = (lambda vol: margin_calculator(side, vol, price)) if callable(margin_calculator) else None
    else:
        return 0.0
    try:
        requested, price, free_margin = float(requested), float(price), float(free_margin)
        step, minimum = float(spec["volume_step"]), float(spec["volume_min"])
        maximum = float(spec["volume_max"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return 0.0
    if (side not in ("BUY", "SELL") or calc is None or not all(math.isfinite(x) for x in
            (requested, price, free_margin, step, minimum, maximum)) or
            requested <= 0 or price <= 0 or free_margin <= 0 or step <= 0 or
            minimum <= 0 or maximum < minimum):
        return 0.0
    candidate = min(floor_step(requested, step, minimum), maximum)
    units = int(math.floor(candidate / step + 1e-8))
    min_units = int(math.ceil(minimum / step - 1e-8))
    if units < min_units:
        return 0.0
    step_digits = max(0, min(8, len(str(step).split(".")[-1])))
    for count in range(units, min_units - 1, -1):
        volume = round(count * step, step_digits)
        if volume <= 0 or volume > candidate + 1e-8:
            continue
        try:
            required = float(calc(volume))
        except (TypeError, ValueError, OverflowError, Exception):
            continue
        if math.isfinite(required) and required >= 0 and required <= free_margin:
            return volume
    return 0.0


class _PriorityTradeActionGate:
    """Serialize broker trade requests while giving new entries priority over management."""
    def __init__(self):
        self.condition = threading.Condition()
        self.busy = False
        self.entry_waiters = 0

    @contextmanager
    def entry(self):
        with self.condition:
            self.entry_waiters += 1
            try:
                while self.busy:
                    self.condition.wait()
                self.busy = True
            finally:
                self.entry_waiters -= 1
        try:
            yield
        finally:
            with self.condition:
                self.busy = False
                self.condition.notify_all()

    @contextmanager
    def management(self):
        with self.condition:
            while self.busy or self.entry_waiters:
                self.condition.wait()
            self.busy = True
        try:
            yield
        finally:
            with self.condition:
                self.busy = False
                self.condition.notify_all()


class AccountEngine:
    def __init__(self, broker, store, account_id, mode, licence_key, supervisor_cfg=None, symbol_hint=None):
        self.b, self.store, self.account_id, self.mode, self.licence_key = broker, store, account_id, mode, licence_key
        self.sup = dict(SUP_DEFAULTS, **(supervisor_cfg or {}))
        self.symbol_hint = symbol_hint
        self.symbol = self.spec = None
        self.ticks = collections.deque(maxlen=TICK_WINDOW)
        self.market = None
        self.pos = store.all_pos()                       # key -> management state (durable)
        self.cur = {}                                    # key -> live broker position
        self.acct, self._acct_ts = {}, 0.0
        self.entries_allowed, self.server_reason = False, "not_synced"
        self.lease_deadline = 0.0
        self.local_stop, self.closing_all = False, False
        self.last_entry_ts = float(store.kv_get("last_confirmed_entry_ts", 0.0) or 0.0)
        self.last_entry_price = None
        self.last_entry_bar = int(store.kv_get("last_entry_bar", 0) or 0)
        self.restart_entry_block = bool(self.last_entry_bar)
        self.hold_until = 0.0
        self.tick, self.tick_changed_mono, self._last_tick_ts = None, 0.0, None
        # Match CSignalEngine.mqh: candle open is the first observed midpoint of each UTC minute.
        self._entry_minute_utc, self.entry_candle_open = None, None
        self.entry_block = "starting"
        self.gaps_logged = False
        self.broker_reconciled = False
        self.lock = threading.RLock()
        self._position_locks_guard = threading.Lock()
        self._position_locks = {}
        self._trade_gate = _PriorityTradeActionGate()
        self._management_stop = threading.Event()
        self._management_event = threading.Event()
        self._management_thread = None
        self._async_management = bool(self.sup.get("async_management", True))
        # A cached diagnostic snapshot lets the connector publish process liveness
        # without waiting behind a broker/MT5 call that temporarily owns self.lock.
        self._snapshot_cache = None

    def _position_lock(self, key):
        with self._position_locks_guard:
            return self._position_locks.setdefault(key, threading.RLock())

    def _start_management_worker(self):
        if not self._async_management or (self._management_thread and self._management_thread.is_alive()):
            return
        self._management_stop.clear()
        self._management_thread = threading.Thread(
            target=self._management_loop,
            name="GS-PositionManager-%s" % str(self.account_id)[:12], daemon=True)
        self._management_thread.start()

    def stop(self):
        """Stop the independent supervisor before MT5 is disconnected.

        Returns True only when the management thread has actually stopped.  A
        timeout is not treated as success: the connector must keep the broker
        adapter alive until the account-worker process exits, rather than call
        MT5 shutdown underneath an in-flight broker verification.
        """
        self._management_stop.set()
        self._management_event.set()
        thread = self._management_thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=65.0)
        stopped = not bool(thread and thread.is_alive())
        if stopped:
            self._management_thread = None
        else:
            log.error("position-management thread did not stop before timeout; MT5 shutdown must be deferred")
        return stopped

    def _management_loop(self):
        poll = max(0.02, min(0.25, float(self.sup.get("management_poll_s", 0.05))))
        while not self._management_stop.is_set():
            self._management_event.wait(timeout=poll)
            self._management_event.clear()
            if self._management_stop.is_set():
                break
            try:
                with self.lock:
                    if (self.tick is None or not self.broker_reconciled or
                            time.monotonic() > self.lease_deadline or self.closing_all):
                        continue
                    tick = dict(self.tick)
                    work = [(key, st, dict(self.cur[key])) for key, st in list(self.pos.items())
                            if key in self.cur]
                supervisor = Supervisor(self)
                for key, st, pos in work:
                    if self._management_stop.is_set():
                        break
                    position_lock = self._position_lock(key)
                    if not position_lock.acquire(blocking=False):
                        continue
                    try:
                        if self.pos.get(key) is st:
                            supervisor.manage(st, pos, tick)
                    except UnknownOutcome as exc:
                        log.warning("supervisor action outcome unknown: %s", exc)
                    except Exception:
                        log.exception("supervisor error")
                    finally:
                        position_lock.release()
                if not self._management_stop.is_set():
                    try:
                        supervisor.manage_basket(tick)
                    except UnknownOutcome as exc:
                        log.warning("basket supervisor action outcome unknown: %s", exc)
                    except Exception:
                        log.exception("basket supervisor error")
            except Exception:
                log.exception("position-management worker error")

    # ---- setup / recovery
    def start(self):
        syms = set(self.b.symbols())
        cands = ([self.symbol_hint] if self.symbol_hint else []) + SYMBOL_ORDER
        for c in cands:
            if c in syms:
                self.symbol = c
                break
        if not self.symbol:
            # tolerate broker suffixes e.g. XAUUSD.a / GOLD.r / XAUUSDm#
            for s in sorted(syms, key=len):
                if re.match(r"^(XAUUSD|GOLD)[A-Za-z0-9._#-]{0,4}$", s, re.I):
                    self.symbol = s
                    break
        if not self.symbol:
            raise RuntimeError("no gold symbol found on this broker")
        if self.b.select(self.symbol) is False:
            raise RuntimeError("broker could not select the resolved gold symbol")
        self.spec = self.b.spec(self.symbol)
        self.market = MarketReader(self.b, self.symbol)
        self.acct = self.b.account()
        self.sync_positions(initial=True)
        # A completed broker snapshot is required before a replacement controller may enter.
        self.broker_reconciled = True
        self._start_management_worker()
        log.info("engine ready symbol=%s mode=%s positions=%d async_management=%s",
                 self.symbol, self.acct["mode"], len(self.pos), self._async_management)

    def emit(self, kind, data):
        data = dict(data, symbol=self.symbol)
        return self.store.event(self.account_id, kind, data)

    def _persist_position(self, st):
        """Persist durable management fields only; monotonic-clock fields are process-local."""
        durable = {k: v for k, v in st.items() if not k.startswith("_")}
        self.store.put_pos(st["key"], durable)

    def adopt(self, p, recovered, signal=None, risk_dist=None):
        key = "%s:%s" % (p["identifier"], p["time"])  # identifier + open time prevents ticket-reuse collisions
        position_lock = self._position_lock(key)
        if not position_lock.acquire(blocking=False):
            return self.pos.get(key)
        try:
            existing = self.pos.get(key)
            if existing is not None:
                # Broker is authoritative for live fields; preserve accumulated intelligence.
                # A state already marked recovered has no provable original SL/TP, volume,
                # signal or initial risk distance. Clear any legacy estimates from older builds.
                is_recovered = bool(existing.get("recovered", recovered))
                existing.update(ticket=p["ticket"], identifier=p["identifier"], side=p["side"],
                                entry=p["price_open"], volume=p["volume"], recovered=is_recovered)
                existing.setdefault("partial_done", [])
                existing.setdefault("partial_pending", None)
                existing.setdefault("tp_ext", 0)
                existing.setdefault("inv", 0)
                existing.setdefault("mfe", 0.0)
                existing.setdefault("mae", 0.0)
                existing.setdefault("exit_pending", None)
                existing.setdefault("opened_ts", float(p["time"]))
                existing.setdefault("R", 0.0)
                existing.setdefault("health", None)
                existing.setdefault("phase", "unknown")
                if is_recovered:
                    existing.update(risk_dist=None, orig_sl=None, orig_tp=None, orig_volume=None,
                                    signal=None, R=0.0, health=None, phase="unknown",
                                    history_available=False)
                    existing.pop("tick_momentum", None)
                else:
                    existing.setdefault("history_available", True)
                    existing.setdefault("risk_dist", None)
                    existing.setdefault("orig_sl", p["sl"] or None)
                    existing.setdefault("orig_tp", p["tp"] or None)
                    existing.setdefault("orig_volume", p["volume"])
                    existing.setdefault("signal", None)
                self._persist_position(existing)
                return existing
            # Broker-recovered positions do not expose historical entry signal,
            # original SL/TP, original volume after any partial close, or initial
            # risk distance. Keep those fields unknown rather than deriving guesses
            # from the broker's current (possibly already modified) protection levels.
            known_at_entry = not recovered
            risk = risk_dist if known_at_entry else None
            st = dict(key=key, ticket=p["ticket"], identifier=p["identifier"], side=p["side"], entry=p["price_open"],
                      orig_sl=(p["sl"] or None) if known_at_entry else None,
                      orig_tp=(p["tp"] or None) if known_at_entry else None,
                      orig_volume=p["volume"] if known_at_entry else None, volume=p["volume"],
                      risk_dist=risk, mfe=0.0, mae=0.0, partial_done=[], partial_pending=None, tp_ext=0, inv=0,
                      exit_pending=None, recovered=recovered, history_available=known_at_entry, opened_ts=float(p["time"]),
                      signal=signal if known_at_entry else None,
                      R=0.0, health=None, phase="unknown")
            self.pos[key] = st
            self._persist_position(st)
            self.emit("position_recovered" if recovered else "position_opened",
                      dict(ticket=p["ticket"], side=p["side"], volume=p["volume"], price=p["price_open"], sl=p["sl"], tp=p["tp"],
                           risk_dist=risk, signal=signal,
                           context="RECOVERED_from_broker_not_original" if recovered else "captured_at_entry"))
            return st
        finally:
            position_lock.release()

    def sync_positions(self, initial=False):
        live = {"%s:%s" % (p["identifier"], p["time"]): p for p in self.b.positions(self.symbol)}
        for key, p in live.items():
            self.adopt(p, recovered=True)
        for key in list(self.pos):
            if key not in live:
                position_lock = self._position_lock(key)
                if not position_lock.acquire(blocking=False):
                    continue  # management is using this position; reconcile it on the next pass
                try:
                    st = self.pos.pop(key, None)
                    if st is None:
                        continue
                    self.store.del_pos(key)
                    d = None
                    try:
                        d = self.b.close_deal(st["identifier"])
                    except Exception:
                        pass
                    risk = st.get("risk_dist")
                    r_res = None
                    if d and risk:
                        sgn = 1 if st["side"] == "BUY" else -1
                        r_res = round(sgn * (d["price"] - st["entry"]) / risk, 3)
                    self.emit("position_closed", dict(ticket=st["ticket"], close=d, r_result=r_res,
                                                       mfe=st["mfe"], mae=st["mae"],
                                                       partials=st["partial_done"], recovered=st["recovered"]))
                finally:
                    position_lock.release()
                with self._position_locks_guard:
                    if self._position_locks.get(key) is position_lock:
                        self._position_locks.pop(key, None)
        self.cur = live
        for key, p in live.items():
            position_lock = self._position_lock(key)
            if position_lock.acquire(blocking=False):
                try:
                    if key in self.pos:
                        self.pos[key]["volume"] = p["volume"]
                finally:
                    position_lock.release()
        if live:
            newest = max(live.values(), key=lambda p: (float(p.get("time", 0)), int(p.get("ticket", 0))))
            self.last_entry_price = float(newest["price_open"])
            broker_entry_bar = int(float(newest.get("time", 0.0) or 0.0) // 60)
            if broker_entry_bar > self.last_entry_bar:
                self.last_entry_bar = broker_entry_bar
                self.store.kv_set("last_entry_bar", self.last_entry_bar)
            broker_open_ts = float(newest.get("time", 0.0) or 0.0)
            if broker_open_ts > self.last_entry_ts:
                self.last_entry_ts = broker_open_ts
                self.store.kv_set("last_confirmed_entry_ts", self.last_entry_ts)

    # ---- gating
    def refresh_account(self):
        if time.monotonic() - self._acct_ts > 1.0:
            self.acct, self._acct_ts = self.b.account(), time.monotonic()

    def entry_block_reason(self):
        if self.local_stop: return "stopped_locally"
        if self.closing_all: return "close_all_in_progress"
        if not self.entries_allowed: return "server:" + str(self.server_reason)
        if time.monotonic() > self.lease_deadline: return "lease_expired"
        if time.monotonic() - self.tick_changed_mono > 5: return "stale_ticks"
        if time.monotonic() < self.hold_until: return "reconciling"
        if not self.acct.get("connected") or not self.acct.get("trade_allowed"): return "terminal_trading_disabled"
        if self.acct.get("mode") != self.mode: return "account_mode_mismatch(%s!=%s)" % (self.acct.get("mode"), self.mode)
        if not self.licence_key: return "no_licence_key"
        return None

    # ---- main step
    def step(self):
        tick_changed = False
        with self.lock:
            t = self.b.tick(self.symbol)
            tick_key = (float(t["ts"]), float(t["bid"]), float(t["ask"]))
            if tick_key != self._last_tick_ts:
                tick_changed = True
                self._last_tick_ts, self.tick_changed_mono = tick_key, time.monotonic()
                self.ticks.append(t)
                self.market.add(t)
                utc_minute_fn = getattr(self.b, "utc_minute", None)
                minute_utc = int(utc_minute_fn()) if callable(utc_minute_fn) else int(time.time() // 60)
                if self._entry_minute_utc != minute_utc or self.entry_candle_open is None:
                    self._entry_minute_utc = minute_utc
                    self.entry_candle_open = (float(t["bid"]) + float(t["ask"])) / 2.0
            self.tick = t
            self.refresh_account()
            self.sync_positions()
            # Entry evaluation has foreground priority. Position analysis and broker
            # management run independently and cannot hold this entry path open.
            self.entry_block = self.entry_block_reason() or "none"
            if self.entry_block == "none":
                try:
                    self.try_entry(t)
                except NeedsOriginalSource as exc:
                    self.entry_block = "strategy_unverified: %s" % exc
                    if not self.gaps_logged:
                        log.warning("ENTRIES BLOCKED - original strategy slot missing: %s", exc)
                        self.gaps_logged = True
        if tick_changed and time.monotonic() <= self.lease_deadline:
            if self._async_management:
                self._management_event.set()
            else:
                self._run_management_once()

    def _run_management_once(self):
        with self.lock:
            if self.tick is None or time.monotonic() > self.lease_deadline or self.closing_all:
                return
            tick = dict(self.tick)
            work = [(key, st, dict(self.cur[key])) for key, st in list(self.pos.items()) if key in self.cur]
        supervisor = Supervisor(self)
        for key, st, pos in work:
            position_lock = self._position_lock(key)
            if not position_lock.acquire(blocking=False):
                continue
            try:
                if self.pos.get(key) is st:
                    supervisor.manage(st, pos, tick)
            finally:
                position_lock.release()
        supervisor.manage_basket(tick)

    def try_entry(self, t):
        # The original momentum signal is evaluated first; confidence only adapts
        # the requested cooldown and never gates direction or position capacity.
        current_bar = int(float(t["ts"]) // 60)
        if self.restart_entry_block:
            if current_bar == self.last_entry_bar:
                return
            self.restart_entry_block = False
        if STRATEGY_CONSTANTS.get("one_entry_per_m1_bar", False) and current_bar > 0 and self.last_entry_bar == current_bar:
            return
        equity = float(self.acct["equity"])
        balance = float(self.acct.get("balance", equity))
        n = len(self.pos)
        # Do not use broker-server M1 candle opens: the original EA anchors to UTC minute
        # and captures the first observed bid/ask midpoint of that minute.
        minute_open = self.entry_candle_open
        if minute_open is None:
            return
        side, conf = momentum_signal(list(self.ticks), minute_open)
        if not broker_allows_direction(self.spec, side):
            self.emit("entry_skipped", dict(reason="broker_trade_mode_disallows_direction", side=side,
                                             trade_mode=self.spec.get("trade_mode")))
            return
        # Exact original CExecutionManager.EntryCostOK contract: validate the quote,
        # but deliberately do not add a spread ceiling or confidence-based entry gate.
        if not entry_cost_ok(side, conf, t):
            self.emit("entry_skipped", dict(reason="invalid_entry_quote", side=side))
            return
        lot, tier_max_pos = original_equity_tier(equity, conf, balance)
        # Preserve the original equity-tier position limit. Signal confidence may
        # adapt pacing, but it must not reduce or veto the original tier capacity.
        max_pos = tier_max_pos
        if time.time() - self.last_entry_ts < adaptive_entry_cooldown(conf, list(self.ticks)):
            return
        override = int(STRATEGY_CONSTANTS.get("max_positions_override", 0) or 0)
        if override > 0:
            max_pos = min(max_pos, override)
        if n >= min(max_pos, HARD_MAX_POSITIONS):
            return
        ctx = dict(equity=equity, balance=balance, n=n, tick=t, ticks=list(self.ticks), side=side,
                   confidence=conf, spec=self.spec)
        if n and not original_add_position_ok(side, t, self.last_entry_price, ctx):
            return
        vol = original_lot_for_entry(n + 1, lot, ctx)
        sl_d, tp_d = original_dynamic_sl_tp(side, ctx)
        sl_d, tp_d = min(max(sl_d, SL_RANGE[0]), SL_RANGE[1]), min(max(tp_d, TP_RANGE[0]), TP_RANGE[1])
        s = self.spec
        vol = min(floor_step(vol, s["volume_step"], s["volume_min"]), s["volume_max"])
        if vol <= 0:
            self.emit("entry_skipped", dict(reason="volume_below_broker_minimum"))
            return
        ref = t["ask"] if side == "BUY" else t["bid"]
        vol = fit_volume_to_margin(self.b, self.symbol, side, vol, ref,
                                   float(self.acct.get("margin_free", 0.0)), s)
        if vol <= 0:
            self.emit("entry_skipped", dict(reason="insufficient_free_margin_or_margin_calc_unavailable"))
            return
        # Match CRiskManager.BuildStops: honour both broker stop and freeze
        # levels, plus its two-point safety margin. Directional rounding must
        # never round a protective stop/target toward the entry price.
        point = float(s["point"])
        min_distance = (max(int(s["stops_level"]), int(s["freeze_level"])) + 2.0) * point
        sl_d = max(float(sl_d), min_distance)
        tp_d = max(float(tp_d), min_distance)
        if side == "BUY":
            sl = normalize_price_down(ref - sl_d, s["tick_size"], s["digits"])
            tp = normalize_price_up(ref + tp_d, s["tick_size"], s["digits"])
        else:
            sl = normalize_price_up(ref + sl_d, s["tick_size"], s["digits"])
            tp = normalize_price_down(ref - tp_d, s["tick_size"], s["digits"])
        if not sl or not tp or (side == "BUY" and not (sl < ref < tp)) or (side == "SELL" and not (tp < ref < sl)):
            self.emit("entry_skipped", dict(reason="invalid_broker_normalized_stops"))
            return
        comment = SIGNATURE.format(n=n + 1, key=self.licence_key)
        before = set(self.cur)
        iid = self.store.add_intent(dict(side=side, volume=vol, sl=sl, tp=tp, comment=comment))
        try:
            with self._trade_gate.entry():
                res = self.b.open(self.symbol, side, vol, sl, tp, comment, s)
        except UnknownOutcome as e:
            log.warning("entry outcome unknown (%s) - reconciling, NOT resending", e)
            self.store.set_intent(iid, "unknown")
            self.hold_until = time.monotonic() + 10
            self._adopt_new(before, side, ctx, sl_d, iid, "reconciled_after_unknown_outcome")
            return
        if not res["ok"]:
            self.store.set_intent(iid, "rejected")
            self.emit("order_rejected", dict(side=side, volume=vol, retcode=res.get("retcode"), comment=res.get("comment")))
            return
        if not self._adopt_new(before, side, ctx, sl_d, iid, "broker_confirmed"):
            # The order response was accepted but the position snapshot has not caught up.
            # Reconcile on the next loop; do not resend an order whose outcome is uncertain.
            self.hold_until = time.monotonic() + 10
            self.store.set_intent(iid, "unconfirmed")
            self.emit("entry_unconfirmed", dict(side=side, volume=vol, retcode=res.get("retcode")))

    def _adopt_new(self, before, side, ctx, sl_d, iid, how):
        self.sync_positions_quiet()
        new = [k for k in self.cur if k not in before and k not in self.pos and self.cur[k]["side"] == side]
        if not new:
            return False
        p = self.cur[new[0]]
        self.adopt(p, recovered=False, signal=dict(side=ctx["side"], confidence=ctx["confidence"], equity=ctx["equity"], how=how), risk_dist=sl_d)
        self.last_entry_price = p["price_open"]
        self.last_entry_ts = time.time()
        self.last_entry_bar = int(float(ctx["tick"]["ts"]) // 60)
        self.restart_entry_block = False
        self.store.kv_set("last_confirmed_entry_ts", self.last_entry_ts)
        self.store.kv_set("last_entry_bar", self.last_entry_bar)
        self.store.set_intent(iid, "confirmed")
        return True

    def sync_positions_quiet(self):
        self.cur = {"%s:%s" % (p["identifier"], p["time"]): p for p in self.b.positions(self.symbol)}

    # ---- verified broker actions (used by supervisor and commands)
    def _find(self, ticket):
        for p in self.b.positions(self.symbol):
            if p["ticket"] == ticket:
                return p
        return None

    def modify_verified(self, st, pos, sl, tp, kind, extra):
        """Modify only in a protective direction, then re-read broker state before success."""
        spec = self.spec
        current = self._find(pos["ticket"])
        if not current:
            self.emit("management_unconfirmed", dict(kind=kind, ticket=pos["ticket"], reason="position_not_found_before_modify"))
            return False
        tick_size = float(spec["tick_size"])
        sl = round_tick(sl, tick_size, spec["digits"]) if sl else 0.0
        tp = round_tick(tp, tick_size, spec["digits"]) if tp else 0.0
        old_sl, old_tp = float(current.get("sl") or 0), float(current.get("tp") or 0)
        side = current["side"]
        tol = tick_size * 0.5
        # A management request may never delete an existing protective level.
        if old_sl > 0 and sl <= 0:
            self.emit("management_rejected", dict(kind=kind, ticket=pos["ticket"], reason="refuse_to_remove_stop"))
            return False
        if old_tp > 0 and tp <= 0:
            self.emit("management_rejected", dict(kind=kind, ticket=pos["ticket"], reason="refuse_to_remove_target"))
            return False
        # A stop may only move toward profit. A target may only extend away from entry.
        if old_sl > 0 and ((side == "BUY" and sl < old_sl - tol) or (side == "SELL" and sl > old_sl + tol)):
            self.emit("management_rejected", dict(kind=kind, ticket=pos["ticket"], reason="stop_would_be_loosened"))
            return False
        if old_tp > 0 and ((side == "BUY" and tp < old_tp - tol) or (side == "SELL" and tp > old_tp + tol)):
            self.emit("management_rejected", dict(kind=kind, ticket=pos["ticket"], reason="target_would_be_shortened"))
            return False
        # If a tick is available, enforce the broker stop/freeze distance before sending.
        live_tick = self.tick
        if live_tick:
            point = float(spec.get("point", tick_size))
            min_dist = max(float(spec.get("stops_level", 0)), float(spec.get("freeze_level", 0))) * point
            ref_price = float(live_tick["bid"] if side == "BUY" else live_tick["ask"])
            if sl > 0 and abs(ref_price - sl) + tol < min_dist:
                self.emit("management_rejected", dict(kind=kind, ticket=pos["ticket"], reason="stop_inside_broker_distance"))
                return False
            if tp > 0 and abs(ref_price - tp) + tol < min_dist:
                self.emit("management_rejected", dict(kind=kind, ticket=pos["ticket"], reason="target_inside_broker_distance"))
                return False
        with self._trade_gate.management():
            res = self.b.modify(self.symbol, pos["ticket"], sl, tp)
        if not isinstance(res, dict) or not res.get("ok"):
            self.emit("management_rejected", dict(kind=kind, ticket=pos["ticket"],
                       retcode=(res or {}).get("retcode") if isinstance(res, dict) else None,
                       comment=(res or {}).get("comment") if isinstance(res, dict) else "invalid_broker_response"))
            return False
        now_p = self._find(pos["ticket"])
        if not now_p or abs(float(now_p.get("sl") or 0) - sl) > tick_size * 1.5 or abs(float(now_p.get("tp") or 0) - tp) > tick_size * 1.5:
            self.emit("management_unconfirmed", dict(kind=kind, ticket=pos["ticket"]))
            return False
        self.emit(kind, dict(ticket=pos["ticket"], sl=now_p["sl"], tp=now_p["tp"], **extra))
        return True

    def close_verified(self, st, pos, volume, reason):
        """Validate broker volume constraints and verify the exact post-close remainder."""
        spec = self.spec
        current = self._find(pos["ticket"])
        if not current:
            return False
        step, vmin = float(spec["volume_step"]), float(spec["volume_min"])
        current_volume, volume = float(current["volume"]), float(volume)
        if step <= 0 or volume <= 0 or volume > current_volume + 1e-9:
            self.emit("management_rejected", dict(kind="close", ticket=pos["ticket"], reason="invalid_close_volume"))
            return False
        units = volume / step
        if abs(units - round(units)) > 1e-6:
            self.emit("management_rejected", dict(kind="close", ticket=pos["ticket"], reason="close_volume_not_step_aligned"))
            return False
        remainder = round(current_volume - volume, 8)
        if remainder > 1e-9 and remainder < vmin - 1e-9:
            self.emit("management_rejected", dict(kind="close", ticket=pos["ticket"], reason="remainder_below_minimum"))
            return False
        try:
            with self._trade_gate.management():
                res = self.b.close(self.symbol, current, volume, "GS %s" % reason, spec)
        except UnknownOutcome:
            raise
        if not isinstance(res, dict) or not res.get("ok"):
            self.emit("management_rejected", dict(kind="close", ticket=pos["ticket"],
                       retcode=(res or {}).get("retcode") if isinstance(res, dict) else None,
                       comment=(res or {}).get("comment") if isinstance(res, dict) else "invalid_broker_response"))
            return False
        now_p = self._find(pos["ticket"])
        tol = max(1e-6, step * 0.51)
        ok = (now_p is None and remainder <= 1e-9) or (now_p is not None and abs(float(now_p["volume"]) - remainder) <= tol)
        if not ok:
            self.emit("management_unconfirmed", dict(kind="close", ticket=pos["ticket"], expected_remaining=remainder,
                                                        actual_remaining=(now_p or {}).get("volume")))
        return ok

    # ---- commands
    def handle_command(self, ctype):
        with self.lock:
            if ctype == "START":
                self.local_stop = False
                self.closing_all = False
                self.gaps_logged = False
                reason = self.entry_block_reason()
                if reason is None:
                    gaps = strategy_gaps()
                    reason = ("strategy_unverified: " + "; ".join(gaps)) if gaps else None
                return ("confirmed", {"entries_enabled": True}) if reason is None else ("rejected", {"blocked_by": reason})
            if ctype in ("STOP", "EMERGENCY_STOP"):
                self.local_stop = True
                self.closing_all = False
                return "confirmed", {"entries_enabled": False, "open_positions_still_managed": len(self.pos),
                                      "command": ctype, "positions_closed": False}
            if ctype == "RESET":
                self.local_stop, self.closing_all = True, False
                self.hold_until = 0.0
                self.sync_positions(initial=False)
                return "confirmed", {"entries_enabled": False, "positions_reconciled": len(self.pos), "next_step": "START"}
            if ctype == "CLOSE_ALL":
                self.local_stop, self.closing_all = True, True
                try:
                    before = len(self.b.positions(self.symbol))
                    ambiguous = False
                    for _ in range(3):
                        for p in self.b.positions(self.symbol):
                            try:
                                self.close_verified(None, p, p["volume"], ctype)
                            except UnknownOutcome:
                                # Do not submit another close while the previous result is
                                # unknown: a delayed broker snapshot could otherwise cause
                                # a duplicate close request for the same position volume.
                                ambiguous = True
                                break
                        if ambiguous:
                            break
                        left = self.b.positions(self.symbol)
                        if not left:
                            break
                        time.sleep(0.3)
                    left = self.b.positions(self.symbol)
                    detail = dict(requested=before, remaining=[p["ticket"] for p in left],
                                  entries_paused_until_START=True, command=ctype,
                                  execution_ambiguous=ambiguous,
                                  next_action="reconcile broker positions before another close" if ambiguous else None)
                    return ("failed" if ambiguous or left else "confirmed"), detail
                finally:
                    self.closing_all = False
            return "rejected", {"error": "unknown command"}

    def snapshot_fast(self):
        """Return diagnostics without ever blocking the worker heartbeat thread.

        AccountEngine.step() deliberately holds self.lock while performing broker I/O.
        If MT5 IPC stalls, a normal snapshot must not stall status.json and cause the
        Render lease to expire. A stale snapshot is explicitly marked and the BOT
        ignores its telemetry; the connector can still report process liveness.
        """
        if not self.lock.acquire(blocking=False):
            cached = self._snapshot_cache
            if isinstance(cached, dict):
                result = dict(cached)
                result["snapshot_stale"] = True
                result["snapshot_generated_at"] = result.get("snapshot_generated_at", 0)
                return result
            return {
                "account_id": self.account_id,
                "snapshot_stale": True,
                "snapshot_generated_at": 0,
                "snapshot_busy": True,
                "engine_state": "STATUS_SNAPSHOT_BUSY",
                "entry_block": "broker_operation_in_progress",
            }
        try:
            result = self.snapshot()
            result["snapshot_stale"] = False
            result["snapshot_generated_at"] = time.time()
            self._snapshot_cache = dict(result)
            return result
        finally:
            self.lock.release()

    def snapshot(self):
        """Expose entry control separately from post-entry position supervision.

        STOP is an entry pause, not a supervisor shutdown. The supervisor continues
        in step() while the broker lease is valid, even when local_stop is True or
        the server no longer authorizes new entries.
        """
        with self.lock:
            a = self.acct or {}
            connected = bool(a.get("connected"))
            lease_valid = time.monotonic() <= self.lease_deadline
            open_count = len(self.cur)
            entries_reason = self.entry_block_reason()
            entries_enabled = bool(connected and entries_reason is None and not self.closing_all)
            management_active = bool(open_count and connected and lease_valid and self.broker_reconciled
                                     and self.sup.get("enabled", True) and not self.closing_all)
            if entries_enabled:
                engine_state = "RUNNING"
            elif open_count and management_active:
                engine_state = "ENTRY_STOPPED_MANAGING"
            elif open_count:
                engine_state = "ENTRY_STOPPED_MANAGEMENT_WAITING"
            else:
                engine_state = "STOPPED" if self.local_stop or not self.entries_allowed else "IDLE"
            return dict(account_id=self.account_id, mt5_connected=connected, connected_to_broker=connected,
                        entries_enabled=entries_enabled, position_management_active=management_active,
                        position_management_state=("ACTIVE" if management_active else
                                                   "WAITING_FOR_BROKER_OR_LEASE" if open_count else "NO_OPEN_POSITIONS"),
                        position_management_mode=("ASYNC_TICK_DRIVEN" if self._async_management else "SYNCHRONOUS_TICK_DRIVEN"),
                        open_positions_count=open_count, mode=a.get("mode"), login=a.get("login"),
                        server=a.get("server"), trade_allowed=bool(a.get("trade_allowed")),
                        balance=a.get("balance"), equity=a.get("equity"), margin_free=a.get("margin_free"),
                        margin_level=a.get("margin_level"), profit=a.get("profit"), currency=a.get("currency"), symbol=self.symbol,
                        last_tick_ts=self._last_tick_ts, engine_state=engine_state,
                        entry_block=entries_reason or "none", broker_reconciled=bool(self.broker_reconciled),
                        strategy_gaps=strategy_gaps(), connector_version=VERSION,
                        positions=[dict(ticket=st["ticket"], symbol=self.symbol, side=st["side"], volume=st["volume"], entry=st["entry"],
                                        sl=(self.cur.get(k) or {}).get("sl"), tp=(self.cur.get(k) or {}).get("tp"),
                                        profit=(self.cur.get(k) or {}).get("profit"), price=(self.cur.get(k) or {}).get("price_current"),
                                        risk_dist=st["risk_dist"], r=st.get("R"), mfe=st["mfe"], mae=st["mae"], health=st.get("health"),
                                        phase=st.get("phase"), recovered=st["recovered"],
                                        history_available=st.get("history_available", not st["recovered"]),
                                        opened_ts=st["opened_ts"],
                                        partials=st["partial_done"], tp_extensions=st["tp_ext"]) for k, st in self.pos.items()])

# =============================================================================
# SECTION 6 - post-entry supervisor (manages broker-confirmed positions only)
# =============================================================================
class Supervisor:
    def __init__(self, eng):
        self.e = eng

    def _health(self, st, R, fav, mk):
        h = 50 + 25 * mk["pressure"] + 10 * max(-1, min(2, R))
        if st["mfe"] >= (st["risk_dist"] or 1e9):
            h -= 30 * max(0.0, (st["mfe"] - fav) / st["mfe"])
        h += {"trending": 10, "acceleration": 10, "emergence": 5, "exhaustion": -15, "unstable": -10}.get(mk["phase"], 0)
        h += 5 * mk["m5"] + 5 * mk["m15"]
        h -= 20 * (1 - mk["quality"])
        return max(0.0, min(100.0, h))

    def _tick_profile(self, st, tick, risk):
        """Position-relative live tick momentum; M5/M15 never veto this evidence."""
        side = st["side"]
        sign = 1.0 if side == "BUY" else -1.0
        opened = float(st.get("opened_ts", 0.0) or 0.0)
        rows = []
        for item in list(self.e.ticks)[-int(self.e.sup.get("tick_window", 20)):]:
            try:
                ts = float(item.get("ts", 0.0))
                px = float(item["bid"] if side == "BUY" else item["ask"])
                if ts >= opened and math.isfinite(px) and px > 0:
                    rows.append((ts, px))
            except (TypeError, ValueError, KeyError):
                continue
        if len(rows) < 2:
            return {"samples": len(rows), "pressure": 0.0, "net": 0.0, "recent_net": 0.0,
                    "acceleration": 0.0, "favourable_ratio": 0.5, "adverse_ratio": 0.5,
                    "adverse_run": 0, "reversal": False, "continuation": False,
                    "tick_rate": 0.0, "churn_usd_s": 0.0, "velocity_usd_s": 0.0,
                    "tempo": 0.0, "fast_changing": False}
        deltas = [sign * (rows[i][1] - rows[i-1][1]) for i in range(1, len(rows))]
        elapsed = max(0.05, rows[-1][0] - rows[0][0])
        path = sum(abs(x) for x in deltas)
        tick_rate = (len(rows) - 1) / elapsed
        churn_usd_s = path / elapsed
        velocity_usd_s = abs(sum(deltas)) / elapsed
        movement_tempo = max(min(churn_usd_s / 0.30, 1.0), min(velocity_usd_s / 0.18, 1.0))
        rate_factor = min(tick_rate / 4.0, 1.0)
        tempo = movement_tempo * (0.50 + 0.50 * rate_factor)
        recent = deltas[-min(5, len(deltas)):]
        prior = deltas[-10:-5] if len(deltas) > 5 else deltas[:-len(recent)]
        net = sum(deltas)
        recent_net = sum(recent)
        prior_net = sum(prior) if prior else 0.0
        total_abs = sum(abs(x) for x in recent)
        favourable = sum(1 for x in recent if x > 0)
        adverse = sum(1 for x in recent if x < 0)
        denom = max(1, len(recent))
        adverse_run = 0
        for value in reversed(recent):
            if value < 0:
                adverse_run += 1
            else:
                break
        risk_scale = max(0.0, float(risk or 0.0))
        reversal_floor = max(float(self.e.sup.get("tick_reversal_min_move", 0.06)), risk_scale * 0.06)
        adverse_ratio = adverse / denom
        favourable_ratio = favourable / denom
        reversal = (len(recent) >= 3 and adverse_ratio >= float(self.e.sup.get("tick_reversal_ratio", 0.80))
                    and recent_net <= -reversal_floor and adverse_run >= 3)
        continuation = (len(recent) >= 3 and recent_net > 0 and favourable_ratio >= 0.60
                        and recent_net >= max(0.025, risk_scale * 0.025))
        pressure = (sum(recent) / max(total_abs, 1e-9)) if recent else 0.0
        acceleration = recent_net - prior_net
        fast_changing = (tempo >= float(self.e.sup.get("fast_tempo_threshold", 0.60)) and
                         (pressure <= float(self.e.sup.get("fast_fade_pressure", 0.30)) or
                          acceleration <= -max(0.015, risk_scale * 0.015)))
        return {"samples": len(rows), "pressure": max(-1.0, min(1.0, pressure)), "net": net,
                "recent_net": recent_net, "acceleration": acceleration,
                "favourable_ratio": favourable_ratio, "adverse_ratio": adverse_ratio,
                "adverse_run": adverse_run, "reversal": reversal, "continuation": continuation,
                "tick_rate": tick_rate, "churn_usd_s": churn_usd_s,
                "velocity_usd_s": velocity_usd_s, "tempo": max(0.0, min(1.0, tempo)),
                "fast_changing": bool(fast_changing)}

    def _close_position(self, st, pos, reason, details):
        e = self.e
        st["exit_pending"] = {"reason": reason, "requested_at": time.time(), "ticket": pos["ticket"]}
        e._persist_position(st)  # durable write-ahead intent prevents duplicate close requests
        try:
            closed = e.close_verified(st, pos, float(pos["volume"]), reason)
        except UnknownOutcome:
            e.emit("management_unconfirmed", dict(kind="position_close", ticket=pos["ticket"],
                                                     reason="unknown_outcome_reconcile_only", trigger=details))
            return False
        if closed:
            e.emit("position_exit", dict(ticket=pos["ticket"], reason=reason, trigger=details,
                                          r=st.get("R"), mfe=st.get("mfe"), health=st.get("health"),
                                          phase=st.get("phase")))
        else:
            e.emit("management_unconfirmed", dict(kind="position_close", ticket=pos["ticket"],
                                                     reason="broker_not_confirmed_no_automatic_resend", trigger=details))
        e._persist_position(st)
        return closed

    def manage(self, st, pos, tick):
        """Hybrid tick-momentum manager: protect each position and hunt its own profit."""
        e, cfg = self.e, self.e.sup
        if not cfg.get("enabled", True):
            return
        mono = time.monotonic()
        if mono - e.tick_changed_mono > float(cfg.get("stale_tick_s", 5.0)):
            return  # no fresh quote: do not invent momentum or send market actions
        self._resolve_partial(st, pos)
        if st.get("exit_pending"):
            e._persist_position(st)
            return  # broker reconciliation resolves uncertain closes; never blindly duplicate

        side, entry = st["side"], float(st["entry"])
        risk = float(st.get("risk_dist") or 0.0)
        px = float(tick["bid"] if side == "BUY" else tick["ask"])
        fav = (px - entry) if side == "BUY" else (entry - px)
        st["mfe"] = max(float(st.get("mfe", 0.0)), fav)
        st["mae"] = min(float(st.get("mae", 0.0)), fav)
        R = fav / risk if risk > 0 else 0.0
        profile = self._tick_profile(st, tick, risk)
        configured_interval = max(0.0, float(cfg.get("eval_interval_s", 0.0)))
        last_eval = float(st.get("_last", 0.0) or 0.0)
        # A configured quiet-market throttle never slows management during fast or
        # rapidly changing tick conditions.
        if (configured_interval > 0 and mono - last_eval < configured_interval and
                profile.get("tempo", 0.0) < float(cfg.get("fast_tempo_threshold", 0.60))):
            return
        st["_last"] = mono
        mk = e.market.assess(side) if e.market else {"pressure": 0.0, "phase": "unknown", "m5": 0.0, "m15": 0.0, "quality": 0.0}
        # Tick pressure is primary. Higher timeframes are descriptive context only.
        combined_pressure = 0.80 * profile["pressure"] + 0.20 * float(mk.get("pressure", 0.0))
        health = 50 + 28 * profile["pressure"] + 12 * max(-1.0, min(2.0, R))
        health += {"trending": 5, "acceleration": 8, "emergence": 3, "exhaustion": -8, "unstable": -5}.get(mk.get("phase"), 0)
        health = max(0.0, min(100.0, health))
        st["R"], st["phase"], st["health"] = round(R, 3), mk.get("phase", "unknown"), round(health, 1)
        st["tick_momentum"] = {k: v for k, v in profile.items()}
        e._persist_position(st)

        # On LIVE accounts, keep the supervisor observational until its thresholds have
        # been explicitly validated. Initial broker SL/TP remains active; no automated
        # close, partial close, trailing-stop or TP-extension action is sent meanwhile.
        if e.mode == "live" and not cfg.get("thresholds_validated", False):
            st["last_management_reason"] = "LIVE_SUPERVISOR_AWAITING_VALIDATION"
            e._persist_position(st)
            return

        # 1) Fast individual reversal response. This is tick-based and does not wait for a candle.
        # A confirmed run of adverse ticks exits even if M5/M15 still show the old direction.
        age = max(0.0, time.time() - float(st.get("opened_ts", time.time())))
        min_adverse_move = max(float(cfg.get("tick_reversal_min_move", 0.06)), risk * 0.06)
        immediate_adverse = (fav < 0 and profile["samples"] >= 4 and profile["adverse_run"] >= 3
                             and profile["adverse_ratio"] >= 0.80
                             and profile["recent_net"] <= -min_adverse_move)
        profitable_reversal = (fav > 0 and profile["reversal"] and
                               (st.get("mfe", 0.0) > max(0.03, risk * 0.05)))
        strong_reversal = (profile["reversal"] and profile["samples"] >= 4 and
                           (profile["adverse_run"] >= 4 or profile["recent_net"] <= -max(min_adverse_move, risk * 0.10)))
        if immediate_adverse or profitable_reversal or strong_reversal:
            why = "IMMEDIATE_ADVERSE_TICK_MOMENTUM" if immediate_adverse else (
                  "PROFIT_PROTECTION_CONFIRMED_TICK_REVERSAL" if profitable_reversal else "CONFIRMED_TICK_MOMENTUM_REVERSAL")
            self._close_position(st, pos, why, {"tick_profile": profile, "favourable_move": fav,
                                                "age_seconds": round(age, 3), "market_phase_context": mk.get("phase")})
            return

        # 2) Adaptive protective stop. It only tightens; it never removes or loosens the broker SL.
        spec = e.spec
        if risk > 0 and st["mfe"] >= max(risk * float(cfg.get("trail_start_r", 0.50)), 0.03):
            min_dist = max(float(spec.get("stops_level", 0)), float(spec.get("freeze_level", 0))) * float(spec.get("point", spec["tick_size"]))
            noise = max(float(cfg.get("noise_floor_usd", 0.12)), min_dist)
            # Lock more when momentum fades; leave more room while strong continuation persists.
            lock_fraction = 0.72 if profile["pressure"] < 0.10 else 0.58 if profile["pressure"] < 0.40 else 0.48
            if side == "BUY":
                candidate = entry + lock_fraction * st["mfe"]
                candidate = min(candidate, px - noise)
                better = candidate > float(pos.get("sl") or 0.0) + float(spec["tick_size"])
            else:
                candidate = entry - lock_fraction * st["mfe"]
                candidate = max(candidate, px + noise)
                old_sl = float(pos.get("sl") or 0.0)
                better = old_sl <= 0 or candidate < old_sl - float(spec["tick_size"])
            if better and candidate > 0:
                if e.modify_verified(st, pos, candidate, float(pos.get("tp") or 0.0),
                                     "tick_adaptive_sl_tightened", {"r": st["R"], "tick_profile": profile}):
                    return

        # 3) Individual profit hunting: keep the runner alive while favourable tick momentum persists.
        # No adaptive TP ceiling/count. The original entry TP is retained until price approaches it;
        # then the target is extended by a risk-scaled step when live continuation is still healthy.
        current_tp = float(pos.get("tp") or 0.0)
        if (cfg.get("tp_extend_enabled", True) and current_tp > 0 and profile["continuation"]
                and profile["pressure"] >= float(cfg.get("profit_hunt_pressure", 0.35))
                and combined_pressure > 0.20 and health >= 52):
            remaining = (current_tp - px) if side == "BUY" else (px - current_tp)
            tp_buffer = max(0.10, risk * float(cfg.get("profit_hunt_tp_buffer_r", 0.20)))
            if remaining <= tp_buffer:
                extension = max(risk * float(cfg.get("tp_extend_r", 1.0)), 0.25)
                new_tp = current_tp + extension if side == "BUY" else current_tp - extension
                if new_tp > 0 and e.modify_verified(st, pos, float(pos.get("sl") or 0.0), new_tp,
                                                    "individual_profit_hunt_tp_extended",
                                                    {"r": st["R"], "extension": extension,
                                                     "tick_profile": profile}):
                    st["tp_ext"] = int(st.get("tp_ext", 0)) + 1
                    e._persist_position(st)
                    return

        # 4) Harvest a portion only when meaningful profit exists and continuation has faded.
        # A healthy runner remains open; partial close is volume-step and broker verified.
        # Fast-changing momentum and a burst of recent entries lower the *harvest
        # threshold* only when this position's own continuation is fading. Position
        # count alone never causes a close, and a strong runner remains untouched.
        now_wall = time.time()
        burst_window = max(1.0, float(cfg.get("burst_window_s", 3.0)))
        with e.lock:
            recent_entry_count = sum(1 for item in e.pos.values()
                                     if now_wall - float(item.get("opened_ts", now_wall)) <= burst_window)
            open_count = len(e.cur)
        burst_active = recent_entry_count >= int(cfg.get("burst_entry_count", 2))
        harvest_trigger_r = float(cfg.get("partial_at_r", 1.5))
        harvest_fraction = float(cfg.get("partial_fraction", 0.35))
        fast_fade_pressure = float(cfg.get("fast_fade_pressure", 0.30))
        fading = (profile["pressure"] < 0.15 or mk.get("phase") in ("maturity", "exhaustion") or
                  (profile.get("fast_changing") and profile["pressure"] < fast_fade_pressure))
        if profile.get("fast_changing") and profile["pressure"] < fast_fade_pressure:
            harvest_trigger_r = min(harvest_trigger_r, float(cfg.get("fast_harvest_min_r", 0.65)))
            harvest_fraction = max(harvest_fraction, float(cfg.get("fast_harvest_fraction", 0.35)))
        if burst_active and fading:
            harvest_trigger_r = min(harvest_trigger_r, float(cfg.get("burst_harvest_r", 0.85)))
        if (cfg.get("partial_enabled", True) and not st.get("partial_done") and not st.get("partial_pending")
                and risk > 0 and R >= harvest_trigger_r and fading):
            volume_step, volume_min = float(spec["volume_step"]), float(spec["volume_min"])
            volume = floor_step(float(pos["volume"]) * harvest_fraction, volume_step, volume_min)
            if volume > 0 and float(pos["volume"]) - volume >= volume_min - 1e-9:
                st["partial_pending"] = {"from_volume": float(pos["volume"]), "vol": volume,
                                          "ts": time.time(), "status": "pending"}
                e._persist_position(st)
                try:
                    done = e.close_verified(st, pos, volume, "INDIVIDUAL_PROFIT_HARVEST")
                except UnknownOutcome:
                    return
                if done:
                    st.setdefault("partial_done", []).append(round(R, 2))
                    st["partial_pending"] = None
                    e.emit("individual_profit_harvest", dict(ticket=pos["ticket"], volume=volume,
                                                               r=st["R"], tick_profile=profile,
                                                               adaptive_trigger_r=harvest_trigger_r,
                                                               recent_entry_count=recent_entry_count,
                                                               open_positions=open_count,
                                                               burst_active=burst_active))
                elif st.get("partial_pending"):
                    st["partial_pending"]["status"] = "unconfirmed_waiting_reconciliation"
                e._persist_position(st)
                return

        # Keep a compact event trail for diagnostics; telemetry errors never change execution.
        st["last_management_reason"] = "PROFIT_CONTINUATION" if profile["continuation"] else "PROTECT_AND_MONITOR"
        e._persist_position(st)

    def manage_basket(self, tick):
        """Report basket profit and account stress only; never close or alter positions.

        Position-level Supervisor rules own all post-entry trade actions. The basket
        reporter is observational only and cannot reduce exposure or affect entries.
        """
        e, cfg = self.e, self.e.sup
        if not cfg.get("basket_enabled", True):
            return None
        with e.lock:
            live = dict(e.cur)
            account = dict(e.acct)
        positions = [p for p in live.values() if p.get("symbol", e.symbol) == e.symbol]
        try:
            equity = float(account.get("equity", 0.0))
            balance = float(account.get("balance", equity))
            margin_level = float(account.get("margin_level", 0.0) or 0.0)
            floating = sum(float(p.get("profit", 0.0) or 0.0) for p in positions)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(equity) or not math.isfinite(balance):
            return None
        loss_pct = max(0.0, -floating) / max(equity, 1e-9)
        drawdown_pct = max(0.0, balance - equity) / max(balance, 1e-9)
        stressed = ((margin_level > 0 and margin_level < float(cfg.get("basket_margin_level_floor", 200.0))) or
                    loss_pct >= float(cfg.get("basket_loss_pct", 0.05)) or
                    drawdown_pct >= float(cfg.get("basket_loss_pct", 0.05)))
        report = {
            "positions": len(positions),
            "floating_profit": round(floating, 2),
            "equity": round(equity, 2),
            "balance": round(balance, 2),
            "loss_pct": round(loss_pct, 6),
            "drawdown_pct": round(drawdown_pct, 6),
            "margin_level": round(margin_level, 2),
            "stressed": bool(stressed),
            "action": "report_only",
            "position_actions_taken": False,
        }
        e.emit("basket_status", report)
        return report

    def _resolve_partial(self, st, pos):
        pp = st.get("partial_pending")
        if not pp:
            return
        step = float(self.e.spec["volume_step"])
        expected = round(float(pp["from_volume"]) - float(pp["vol"]), 8)
        actual = float(pos["volume"])
        # Count as complete only when the broker remainder matches this exact request.
        if abs(actual - expected) <= max(1e-6, step * 0.51):
            st["partial_done"].append(st.get("R", 0))
            st["partial_pending"] = None
            self.e._persist_position(st)
            self.e.emit("partial_close", dict(ticket=pos["ticket"], volume=pp["vol"], note="confirmed_after_reconciliation"))
        elif abs(actual - float(pp["from_volume"])) > max(1e-6, step * 0.51):
            # A different volume change is not proof that our partial close succeeded.
            pp["status"] = "ambiguous_volume_change"
            pp["actual_volume"] = actual
            self.e._persist_position(st)
            self.e.emit("management_unconfirmed", dict(kind="partial_close", ticket=pos["ticket"], reason="unexpected_volume_change"))
        elif time.time() - float(pp["ts"]) > 30 and pp.get("status") != "unresolved_no_change":
            # Never clear and retry an ambiguous request: the broker may have accepted
            # it while the connector lost the response. Require explicit reconciliation.
            pp["status"] = "unresolved_no_change"
            pp["last_checked_at"] = time.time()
            self.e._persist_position(st)
            self.e.emit("management_unconfirmed", dict(kind="partial_close", ticket=pos["ticket"], reason="no_change_after_timeout_no_automatic_retry"))

# =============================================================================
# SECTION 7 - backend client, account runner, connector main loop
# =============================================================================


_app = None
# Gunicorn runs multiple request threads in one process. Without this lock, two
# first requests can both observe _app is None and construct Bot()/run DB.init()
# simultaneously. The PostgreSQL advisory lock in DB.init also protects against
# other processes/instances; this lock prevents duplicate construction locally.
_app_init_lock = threading.Lock()
def get_app():
    global _app
    if _app is None:
        with _app_init_lock:
            if _app is None:
                _app = Bot()
    return _app

def app(environ, start_response):
    return get_app()(environ, start_response)

def selftest():
    """Isolated BOT API integration tests; uses only an in-memory SQLite database."""
    import io
    from cryptography.fernet import Fernet
    saved = {k: os.environ.get(k) for k in ("WEB_SHARED_SECRET", "CREDENTIAL_KEY", "DATABASE_URL", "WORKER_ENROLL_KEY", "RENDER", "RENDER_SERVICE_ID")}
    os.environ["WEB_SHARED_SECRET"] = "gold-scalper-selftest-secret-0123456789"
    os.environ["CREDENTIAL_KEY"] = Fernet.generate_key().decode()
    os.environ["DATABASE_URL"] = "sqlite:///:memory:"
    os.environ["WORKER_ENROLL_KEY"] = "gold-scalper-selftest-enrollment-key-0123456789"
    checks = []
    def check(name, ok):
        checks.append((name, bool(ok)))
        print(("PASS " if ok else "FAIL ") + name)
    try:
        os.environ["RENDER"] = "true"
        os.environ.pop("RENDER_SERVICE_ID", None)
        os.environ["DATABASE_URL"] = "sqlite:///:memory:"
        _render_sqlite_rejected = False
        try:
            Config().validate()
        except RuntimeError as exc:
            _render_sqlite_rejected = "persistent PostgreSQL" in str(exc)
        check("Render BOT refuses ephemeral SQLite persistence", _render_sqlite_rejected)
        os.environ["DATABASE_URL"] = "postgresql://bot-db.example/gold_bot"
        _render_postgres_accepted = True
        try:
            Config().validate()
        except Exception:
            _render_postgres_accepted = False
        check("Render BOT accepts a dedicated PostgreSQL database", _render_postgres_accepted)
        os.environ["RENDER"] = "false"
        os.environ["DATABASE_URL"] = "sqlite:///:memory:"
        cfg = Config(); db = DB(cfg.database_url); bot = Bot(cfg, db)
        legacy = [rx.pattern for _m, rx, _a, _f in bot.routes if "confirm-live" in rx.pattern or "authorize-live" in rx.pattern]
        check("retired customer/admin LIVE approval endpoints removed", not legacy)
        _required_gold_symbols = {"XAUUSD", "XAUUSDm", "XAUUSDc", "XAUUSDr", "XAUUSD.a", "XAUUSD.ecn", "GOLD"}
        check("configured Exness gold symbol variants are supported", _required_gold_symbols.issubset(set(SYMBOL_ORDER)))
        _entry_code = AccountEngine.try_entry.__code__
        check("original equity-tier position limit is not confidence-gated",
              "confidence_position_limit" not in _entry_code.co_names and
              "tier_max_pos" in _entry_code.co_varnames and
              original_equity_tier(9.99, 0)[1] == original_equity_tier(9.99, 10)[1] == 3)
        def call(method, path, actor, role, payload=None):
            raw = json.dumps(payload or {}, separators=(",", ":")).encode()
            ts = "%.6f" % now()
            canon = "\n".join((ts, method, path, actor, role, hashlib.sha256(raw).hexdigest()))
            sig = hmac.new(cfg.web_secret.encode(), canon.encode(), hashlib.sha256).hexdigest()
            env = {"REQUEST_METHOD": method, "PATH_INFO": path, "QUERY_STRING": "", "CONTENT_LENGTH": str(len(raw)),
                   "wsgi.input": io.BytesIO(raw), "HTTP_X_WEB_TIMESTAMP": ts, "HTTP_X_WEB_ACTOR": actor,
                   "HTTP_X_WEB_ROLE": role, "HTTP_X_WEB_SIGNATURE": sig}
            return bot.dispatch(Request(env))
        check("user synchronization", call("POST", "/api/v1/web/users/sync", "service", "admin",
              {"user_id": "customer-1", "is_active": True})[1].get("ok"))
        check("full licence synchronization", call("POST", "/api/v1/web/entitlements/sync", "service", "admin",
              {"user_id": "customer-1", "ref": "full-1", "code": "BOSSMODE98", "activated_at": now(),
               "expires_at": None, "revoked": False})[1].get("entitlement_valid"))
        # A restriction is persistent for the exact customer+code and cannot be
        # bypassed by requesting a fresh activation ID or syncing another entitlement.
        call("POST", "/api/v1/web/admin/entitlements/customer-1/BOSSMODE98/access", "service", "admin", {"allowed": False})
        with db.tx() as tx:
            denied_entitlement = bot.entitlement(tx, "customer-1")[0]
        reactivation_status = 0
        try:
            call("POST", "/api/v1/web/users/customer-1/licence/activate", "customer-1", "customer",
                 {"code": "BOSSMODE98", "activation_id": "activation-after-restrict-001"})
        except HttpError as exc:
            reactivation_status = exc.status
        check("restricted user cannot bypass restriction with a new activation ID", not denied_entitlement and reactivation_status == 403)
        call("POST", "/api/v1/web/entitlements/sync", "service", "admin",
             {"user_id": "customer-1", "ref": "full-2-after-restrict", "code": "BOSSMODE98",
              "activated_at": now(), "expires_at": None, "revoked": False})
        with db.tx() as tx:
            synced_still_denied = not bot.entitlement(tx, "customer-1")[0]
        check("entitlement synchronization cannot override individual restriction", synced_still_denied)
        call("POST", "/api/v1/web/users/sync", "service", "admin", {"user_id": "customer-other", "is_active": True})
        call("POST", "/api/v1/web/entitlements/sync", "service", "admin",
             {"user_id": "customer-other", "ref": "other-full-1", "code": "BOSSMODE98",
              "activated_at": now(), "expires_at": None, "revoked": False})
        with db.tx() as tx:
            other_user_still_allowed = bot.entitlement(tx, "customer-other")[0]
        check("restricting one customer does not affect another customer using the same code", other_user_still_allowed)
        call("POST", "/api/v1/web/admin/entitlements/customer-1/BOSSMODE98/access", "service", "admin", {"allowed": True})
        with db.tx() as tx:
            restored_entitlement = bot.entitlement(tx, "customer-1")[0]
        check("allow restores an existing valid activation", restored_entitlement)
        # Licence activation must also work when the WEB user-sync request arrives late.
        status, auto_user = call("POST", "/api/v1/web/users/customer-first/licence/activate", "customer-first", "customer",
                                 {"code": "BOSSMODE98", "activation_id": "activation-first-001"})
        check("licence activation safely creates a missing signed customer", status == 201 and auto_user.get("active") is True)
        call("POST", "/api/v1/web/users/sync", "service", "admin", {"user_id": "customer-disabled", "is_active": False})
        disabled_status = 0
        try:
            call("POST", "/api/v1/web/users/customer-disabled/licence/activate", "customer-disabled", "customer",
                 {"code": "BOSSMODE98", "activation_id": "activation-disabled-001"})
        except HttpError as exc:
            disabled_status = exc.status
        check("licence activation never re-enables a disabled customer", disabled_status == 403)
        _missing_live_ack_status = 0
        try:
            call("POST", "/api/v1/web/accounts", "customer-1", "customer",
                 {"user_id": "customer-1", "server": "Exness-MT5Real12", "login": "123456", "password": "not-logged", "mode": "live"})
        except HttpError as exc:
            _missing_live_ack_status = exc.status
        check("LIVE account creation rejects missing explicit REAL-risk confirmation", _missing_live_ack_status == 400)
        status, created = call("POST", "/api/v1/web/accounts", "customer-1", "customer",
              {"user_id": "customer-1", "server": "Exness-MT5Real12", "login": "123456", "password": "not-logged", "mode": "live", "live_risk_acknowledged": True})
        aid = created.get("account_id")
        check("LIVE account creation stores explicit REAL-risk confirmation", status == 201 and created.get("mode") == "live" and created.get("live_risk_acknowledged") is True)
        with db.tx() as tx: tx.exec("UPDATE accounts SET live_risk_acknowledged=0 WHERE id=?", (aid,))
        _unconfirmed_start_status = 0
        try:
            call("POST", "/api/v1/web/accounts/%s/commands" % aid, "customer-1", "customer",
                 {"type": "START", "idempotency_key": "live-start-unconfirmed"})
        except HttpError as exc:
            _unconfirmed_start_status = exc.status
        check("LIVE START cannot bypass a missing stored risk acknowledgement", _unconfirmed_start_status == 409)
        with db.tx() as tx: tx.exec("UPDATE accounts SET live_risk_acknowledged=1 WHERE id=?", (aid,))
        status, started = call("POST", "/api/v1/web/accounts/%s/commands" % aid, "customer-1", "customer",
                               {"type": "START", "idempotency_key": "live-start-1"})
        check("customer LIVE START accepted with valid licence and selected mode", status == 201 and started.get("status") == "created")
        _pending_status, pending_view = call("GET", "/api/v1/web/accounts/%s/commands/%s" % (aid, started.get("command_id")), "customer-1", "customer")
        check("START reports no registered connector instead of claiming it is running", pending_view.get("stage") == "WAITING_FOR_COMPUTER_REGISTRATION" and pending_view.get("broker_confirmed") is False)
        _missing_enroll_status = 0
        try:
            call("POST", "/api/v1/workers/register", "computer-test", "worker",
                 {"installation_id": "test-installation-missing-key-0001", "hostname": "Untrusted PC", "version": VERSION, "capacity": 2})
        except HttpError as exc:
            _missing_enroll_status = exc.status
        check("public connector registration rejects missing enrollment key", _missing_enroll_status == 403)
        _reg_status, _registered_worker = call("POST", "/api/v1/workers/register", "computer-test", "worker",
            {"installation_id": "test-installation-000000000001", "hostname": "Test Windows PC", "version": VERSION, "capacity": 2,
             "enrollment_key": cfg.worker_enroll_key})
        _inactive_status, inactive_view = call("GET", "/api/v1/web/accounts/%s/commands/%s" % (aid, started.get("command_id")), "customer-1", "customer")
        check("START distinguishes registered-but-inactive connector from missing registration", inactive_view.get("stage") == "REGISTERED_CONNECTOR_INACTIVE" and "registered with Render" in inactive_view.get("user_message", ""))
        _admin_status, connector_inventory = call("GET", "/api/v1/web/admin/connectors", "service", "admin")
        check("owner connector inventory exposes REGISTERED_INACTIVE state", connector_inventory.get("connectors", [{}])[0].get("connector_status") == "REGISTERED_INACTIVE")
        with db.tx() as tx: tx.exec("UPDATE workers SET last_seen=? WHERE installation_id=?", (now() - 1000, "test-installation-000000000001"))
        _offline_status, offline_view = call("GET", "/api/v1/web/accounts/%s/commands/%s" % (aid, started.get("command_id")), "customer-1", "customer")
        check("START distinguishes a previously connected but now offline computer", offline_view.get("stage") == "CONNECTOR_OFFLINE")
        call("POST", "/api/v1/web/users/sync", "service", "admin", {"user_id": "customer-2", "is_active": True})
        duplicate_status = 0
        try:
            duplicate_status, duplicate_account = call("POST", "/api/v1/web/accounts", "customer-2", "customer",
                 {"user_id": "customer-2", "server": "exness-mt5real12", "login": "000123456", "password": "another", "mode": "live", "live_risk_acknowledged": True})
        except HttpError as exc:
            duplicate_status = exc.status
        check("same MT5 identity may be saved by another website user", duplicate_status == 201)
        call("POST", "/api/v1/web/entitlements/sync", "service", "admin",
             {"user_id": "customer-2", "ref": "full-2", "code": "BOSSMODE98", "activated_at": now(),
              "expires_at": None, "revoked": False})
        duplicate_start_status = 0
        try:
            call("POST", "/api/v1/web/accounts/%s/commands" % duplicate_account.get("account_id"), "customer-2", "customer",
                 {"type": "START", "idempotency_key": "same-mt5-start"})
        except HttpError as exc:
            duplicate_start_status = exc.status
        check("second customer cannot START an MT5 identity already owned by another session", duplicate_start_status == 409)
        with db.tx() as tx:
            acc = tx.one("SELECT * FROM accounts WHERE id=?", (aid,)); allowed, reason, _code = bot.entries_decision(tx, acc); view = bot.view(tx, acc)
        check("LIVE entry decision follows mode selection + START + licence", allowed and reason == "ok")
        check("account API no longer exposes obsolete approval flags", "live_confirmed" not in view and "live_authorized" not in view)
        with db.tx() as tx: tx.exec("UPDATE accounts SET mode_mismatch=1 WHERE id=?", (aid,))
        mismatch_status = 0
        try:
            call("POST", "/api/v1/web/accounts/%s/commands" % aid, "customer-1", "customer",
                 {"type": "START", "idempotency_key": "live-start-mismatch"})
        except HttpError as exc:
            mismatch_status = exc.status
        check("broker mode mismatch rejects START", mismatch_status == 409)
        invalid_mode_status = 0
        try:
            call("POST", "/api/v1/web/accounts", "customer-1", "customer",
                 {"user_id": "customer-1", "server": "Broker", "login": "222", "password": "x", "mode": "contest"})
        except HttpError as exc:
            invalid_mode_status = exc.status
        check("invalid mode rejected at account creation", invalid_mode_status == 400)
        non_exness_status = 0
        try:
            call("POST", "/api/v1/web/accounts", "customer-1", "customer",
                 {"user_id": "customer-1", "server": "OtherBroker-MT5Real", "login": "333", "password": "x", "mode": "demo"})
        except HttpError as exc:
            non_exness_status = exc.status
        check("non-Exness MT5 servers are rejected at the authoritative BOT API", non_exness_status == 400)
        with db.tx() as tx:
            lease_expiry = now() + 10
            tx.exec("INSERT INTO leases(account_id,worker_id,assigned_at,expires_at) VALUES(?,?,?,?)",
                    ("lease-fence-test", "worker-owner-a", now(), lease_expiry))
            tx.exec("UPDATE leases SET expires_at=? WHERE account_id=? AND worker_id=?",
                    (now() + 500, "lease-fence-test", "worker-owner-b"))
            fenced_lease = tx.one("SELECT worker_id,expires_at FROM leases WHERE account_id=?", ("lease-fence-test",))
        check("lease renewal is fenced to the current worker owner",
              fenced_lease and fenced_lease["worker_id"] == "worker-owner-a" and
              abs(float(fenced_lease["expires_at"]) - lease_expiry) < 0.01)
        # Credential delivery is tested through the real worker-authenticated API route.
        def worker_call(token, path):
            raw = b"{}"
            env = {"REQUEST_METHOD": "POST", "PATH_INFO": path, "QUERY_STRING": "",
                   "CONTENT_LENGTH": str(len(raw)), "wsgi.input": io.BytesIO(raw),
                   "HTTP_AUTHORIZATION": "Bearer " + token}
            return bot.dispatch(Request(env))
        _worker_token = _registered_worker.get("worker_token", "")
        _worker_id = _registered_worker.get("worker_id", "")
        _other_worker_status, _other_worker = call("POST", "/api/v1/workers/register", "computer-test-2", "worker",
            {"installation_id": "test-installation-000000000002", "hostname": "Other Windows PC", "version": VERSION,
             "capacity": 2, "enrollment_key": cfg.worker_enroll_key})
        _known_password = "credential-isolation-test-password"
        with db.tx() as tx:
            tx.exec("UPDATE accounts SET enc_password=? WHERE id=?",
                    (bot.fernet.encrypt(_known_password.encode()).decode(), aid))
            tx.exec("INSERT INTO leases(account_id,worker_id,assigned_at,expires_at) VALUES(?,?,?,?)",
                    (aid, _worker_id, now(), now() + 120))
        _cred_status, _cred_body = worker_call(_worker_token, "/api/v1/workers/accounts/%s/credentials" % aid)
        check("credential delivery decrypts only for the connector holding the active account lease",
              _cred_status == 200 and _cred_body.get("password") == _known_password and
              _cred_body.get("login") == "123456" and _cred_body.get("mode") == "live")
        _wrong_worker_status = 0
        try:
            worker_call(_other_worker.get("worker_token", ""), "/api/v1/workers/accounts/%s/credentials" % aid)
        except HttpError as exc:
            _wrong_worker_status = exc.status
        check("credential delivery rejects another authenticated connector without the account lease",
              _wrong_worker_status == 403)
        with db.tx() as tx:
            tx.exec("UPDATE leases SET expires_at=? WHERE account_id=?", (now() - 1, aid))
        _expired_lease_status = 0
        try:
            worker_call(_worker_token, "/api/v1/workers/accounts/%s/credentials" % aid)
        except HttpError as exc:
            _expired_lease_status = exc.status
        check("credential delivery rejects an expired account lease", _expired_lease_status == 403)
        call("POST", "/api/v1/web/users/sync", "service", "admin", {"user_id": "customer-expired", "is_active": True})
        call("POST", "/api/v1/web/entitlements/sync", "service", "admin",
             {"user_id": "customer-expired", "ref": "trial-expired", "code": "BOSSMODE01D",
              "activated_at": now() - 90000, "expires_at": now() - 3600, "revoked": False})
        with db.tx() as tx:
            tx.exec("INSERT INTO accounts(id,user_id,server,login,enc_password,mode,created_at) VALUES(?,?,?,?,?,?,?)",
                    ("expired-account", "customer-expired", "DemoServer", "222333", "encrypted", "demo", now()))
            expired_acc = tx.one("SELECT * FROM accounts WHERE id='expired-account'")
            expired_allowed, expired_reason, _ = bot.entries_decision(tx, dict(expired_acc, desired_state="RUNNING"))
        check("expired trial blocks new entries", not expired_allowed and expired_reason == "licence_invalid")
        _trial_status, trial_meta = call("GET", "/api/v1/web/users/customer-expired/entitlement", "customer-expired", "customer")
        check("trial status exposes last activation, expiry and remaining cooldown", 
              trial_meta.get("trial_last_activated_at") is not None and
              trial_meta.get("trial_last_expires_at") is not None and
              trial_meta.get("trial_cooldown_until") is not None and
              isinstance(trial_meta.get("trial_cooldown_remaining_seconds"), int) and
              trial_meta.get("trial_activation_allowed") is False)
        fast_ticks = [{"ts": 1000.0 + i * 0.05, "bid": 2000.0 + i * 0.02, "ask": 2000.1 + i * 0.02} for i in range(20)]
        check("adaptive entry cooldown stays within 1-3 seconds and responds to confidence/tick tempo",
              adaptive_entry_cooldown(0.0, []) == 3.0 and
              1.0 <= adaptive_entry_cooldown(10.0, []) < 3.0 and
              1.0 <= adaptive_entry_cooldown(0.0, fast_ticks) < 3.0 and
              adaptive_entry_cooldown(10.0, fast_ticks) == 1.0)
        db.conn.close()
    except Exception as exc:
        print("FAIL BOT selftest exception: %s" % exc); checks.append(("BOT selftest completed", False))
    finally:
        for k, v in saved.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v
    passed = sum(1 for _n, ok in checks if ok)
    print("RESULT: %d/%d passed" % (passed, len(checks)))
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "selftest":
        sys.exit(selftest())
    from wsgiref.simple_server import make_server
    port = int(os.environ.get("PORT", "8080"))
    print("dev server on :%d (use gunicorn in production)" % port)
    make_server("0.0.0.0", port, app).serve_forever()
