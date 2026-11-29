
"""Create isolated MT5 startup files and GoldScalperEA inputs.

Security properties:
- Validates account, agent, symbol and EA configuration values.
- Requires HTTPS for the backend API.
- Writes credential-bearing files with owner-only permissions.
- Uses atomic file replacement to avoid partially written configurations.
- Keeps the EA disabled at startup; the platform must issue START.
"""

import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit


_AGENT_RE = re.compile(r"[A-Za-z0-9._-]{1,80}")
_SYMBOL_RE = re.compile(r"(?:AUTO|[A-Za-z0-9._-]{1,40})")
_SERVER_RE = re.compile(r"[A-Za-z0-9 ._-]{1,120}")
_WINDOWS_EXPERT_RE = re.compile(r"[A-Za-z0-9 _./\\-]{1,240}")


def _safe_text(value, name):
    """Convert a value to one safe configuration line."""
    if value is None:
        raise ValueError(f"missing_{name}")

    value = str(value)

    if "\r" in value or "\n" in value:
        raise ValueError(f"invalid_{name}")

    if "\x00" in value:
        raise ValueError(f"invalid_{name}")

    return value


def _write_private_file(path, content):
    """Atomically write a file with owner-only permissions."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )

    temporary_path = Path(temporary_name)

    try:
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass

        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            fd = -1
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())

        os.replace(temporary_path, path)

        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

        return path

    except Exception:
        if fd >= 0:
            os.close(fd)

        try:
            temporary_path.unlink(missing_ok=True)
        except OSError:
            pass

        raise


def _validate_api_url(api_url):
    api_url = _safe_text(api_url, "api_url").strip().rstrip("/")

    try:
        parsed = urlsplit(api_url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ValueError("invalid_agent_api_url") from exc

    if (
        parsed.scheme.lower() != "https"
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or any(char.isspace() for char in api_url)
    ):
        raise ValueError("agent_api_url_must_be_valid_https_url")

    if port is not None and not 1 <= port <= 65535:
        raise ValueError("invalid_agent_api_url_port")

    return api_url


def _validate_account_id(account_id):
    if isinstance(account_id, bool):
        raise ValueError("invalid_account_id")

    try:
        account_id = int(account_id)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid_account_id") from exc

    if account_id <= 0:
        raise ValueError("invalid_account_id")

    return account_id


def _validate_magic(magic):
    if isinstance(magic, bool):
        raise ValueError("invalid_magic_number")

    try:
        magic = int(magic)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid_magic_number") from exc

    if not 1 <= magic <= 2147483647:
        raise ValueError("invalid_magic_number")

    return magic


def _validate_symbol(symbol):
    symbol = _safe_text(symbol, "symbol").strip()

    if not _SYMBOL_RE.fullmatch(symbol):
        raise ValueError("invalid_symbol")

    return symbol


def _validate_expert_path(expert_path):
    expert_path = _safe_text(expert_path, "expert_path").strip()

    if not expert_path:
        raise ValueError("invalid_expert_path")

    if not _WINDOWS_EXPERT_RE.fullmatch(expert_path):
        raise ValueError("invalid_expert_path")

    normalized = expert_path.replace("/", "\\")
    parts = normalized.split("\\")

    if (
        normalized.startswith("\\")
        or ":" in normalized
        or any(part in ("", ".", "..") for part in parts)
    ):
        raise ValueError("invalid_expert_path")

    return normalized


def write_ea_set(
    expert_dir,
    api_url,
    agent_id,
    account_id,
    token,
    symbol="AUTO",
    magic=9924102,
    risk_settings=None,
    allow_live_trading=False,
    mode="demo",
):
    """Write GoldScalperEA.set using the actual EA input names.

    MQL5 ENUM_ACCOUNT_TRADE_MODE:
        DEMO    = 0
        CONTEST = 1
        REAL    = 2

    Real-money execution requires both:
        1. mode="live"
        2. allow_live_trading=True

    The EA always starts disabled. The platform must separately authorize
    and issue START before new entries can begin.
    """
    api_url = _validate_api_url(api_url)

    agent_id = _safe_text(agent_id, "agent_id").strip()
    if not _AGENT_RE.fullmatch(agent_id):
        raise ValueError("invalid_agent_id")

    account_id = _validate_account_id(account_id)
    magic = _validate_magic(magic)
    symbol = _validate_symbol(symbol)

    token = _safe_text(token, "ea_token")

    if (
        not token
        or len(token) > 4096
        or any(char in token for char in "\r\n;=")
    ):
        raise ValueError("invalid_ea_token")

    mode = _safe_text(mode, "account_mode").strip().lower()

    if mode not in ("demo", "live"):
        raise ValueError("invalid_account_mode")

    if not isinstance(allow_live_trading, bool):
        raise ValueError("allow_live_trading_must_be_boolean")

    live_ok = mode == "live" and allow_live_trading
    required_mode = 2 if mode == "live" else 0

    values = {
        "InpApiBaseUrl": api_url,
        "InpAgentId": agent_id,
        "InpAccountId": str(account_id),
        "InpAccountToken": token,
        "InpRequiredAccountMode": str(required_mode),
        "InpSymbol": symbol,
        "InpMagic": str(magic),
        "InpAllowLiveTrading": str(live_ok).lower(),
        "InpConfirmRealMoneyTrading": str(live_ok).lower(),
        "InpStartEnabled": "false",
        "InpPollSeconds": "3",
        "InpMaxSlippagePoints": "30",
        "InpMaxPositionsOverride": "0",
        "InpOneEntryPerM1Bar": "false",
    }

    settings = risk_settings if risk_settings is not None else {}

    if not isinstance(settings, dict):
        raise ValueError("risk_settings_must_be_an_object")

    allowed_settings = {
        "max_positions",
        "one_entry_per_m1_bar",
    }

    unsupported = set(settings) - allowed_settings

    if unsupported:
        raise ValueError(
            "unsupported_ea_settings:"
            + ",".join(sorted(str(item) for item in unsupported))
        )

    if "max_positions" in settings:
        value = settings["max_positions"]

        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not 0 <= value <= 18
        ):
            raise ValueError("max_positions_must_be_integer_0_to_18")

        values["InpMaxPositionsOverride"] = str(value)

    if "one_entry_per_m1_bar" in settings:
        value = settings["one_entry_per_m1_bar"]

        if not isinstance(value, bool):
            raise ValueError("one_entry_per_m1_bar_must_be_boolean")

        values["InpOneEntryPerM1Bar"] = str(value).lower()

    lines = []

    for key, value in values.items():
        safe_value = _safe_text(value, "ea_parameter_" + key)
        lines.append(f"{key}={safe_value}")

    content = "\n".join(lines) + "\n"

    folder = Path(expert_dir)
    folder.mkdir(parents=True, exist_ok=True)

    path = folder / "GoldScalperEA.set"

    return _write_private_file(path, content)


def write_config(
    account_dir,
    login,
    server,
    symbol="AUTO",
    password=None,
    expert_path=None,
    parameters_path=None,
    allow_live_trading=False,
    mode="demo",
):
    """Write the temporary MT5 login/startup configuration.

    The caller must delete the returned file after MT5 has read it.
    AccountScheduler already performs that cleanup in a finally block.
    """
    login = _safe_text(login, "mt5_login").strip()
    server = _safe_text(server, "mt5_server").strip()
    symbol = _validate_symbol(symbol)
    password = _safe_text(password, "mt5_password")

    if not login.isdigit() or len(login) > 40:
        raise ValueError("invalid_mt5_login")

    if not _SERVER_RE.fullmatch(server):
        raise ValueError("invalid_mt5_server")

    if not password or len(password) > 512:
        raise ValueError("mt5_password_required")

    mode = _safe_text(mode, "account_mode").strip().lower()
    if mode not in ("demo", "live"):
        raise ValueError("invalid_account_mode")

    if not isinstance(allow_live_trading, bool):
        raise ValueError("allow_live_trading_must_be_boolean")

    # The terminal-wide permission is a second safety gate.
    # It is enabled only for explicitly authorized live accounts.
    terminal_live_allowed = (
        mode == "live" and allow_live_trading is True
    )

    lines = [
        "[Common]",
        f"Login={login}",
        f"Password={password}",
        f"Server={server}",
        "",
        "[Experts]",
        "AllowLiveTrading=" + ("1" if terminal_live_allowed else "0"),
        "AllowDllImport=0",
        "",
        "[StartUp]",
    ]

    if expert_path is not None:
        expert_path = _validate_expert_path(expert_path)
        lines.append("Expert=" + expert_path)

    if parameters_path is not None:
        parameters_path = Path(parameters_path)

        if (
            parameters_path.suffix.lower() != ".set"
            or parameters_path.name in ("", ".", "..")
            or not re.fullmatch(
                r"[A-Za-z0-9 _.-]{1,120}\.set",
                parameters_path.name,
                flags=re.IGNORECASE,
            )
        ):
            raise ValueError("invalid_ea_parameters_path")

        lines.append("ExpertParameters=" + parameters_path.name)

    startup_symbol = "XAUUSD" if symbol == "AUTO" else symbol

    lines.extend([
        f"Symbol={startup_symbol}",
        "Period=M1",
        "",
    ])

    folder = Path(account_dir).resolve()
    folder.mkdir(parents=True, exist_ok=True)

    path = folder / "terminal.transient.ini"

    return _write_private_file(
        path,
        "\n".join(lines),
    )
