
"""Secure MetaEditor compiler adapter, including Wine command wrappers."""

import math
import os
import shlex
import shutil
import subprocess
import time
from pathlib import Path


DEFAULT_TIMEOUT = 180
MAX_TIMEOUT = 900


def _command_parts(metaeditor):
    if isinstance(metaeditor, str):
        command = shlex.split(metaeditor)
    elif isinstance(metaeditor, (list, tuple)):
        command = list(metaeditor)
    else:
        raise ValueError("invalid_METAEDITOR_COMMAND")

    if not command:
        raise ValueError("METAEDITOR_COMMAND_required")

    if any(not isinstance(part, str) or not part.strip() for part in command):
        raise ValueError("invalid_METAEDITOR_COMMAND")

    executable = command[0]

    if os.path.sep in executable or (
        os.path.altsep and os.path.altsep in executable
    ):
        executable_path = Path(executable).expanduser()

        if not executable_path.is_file():
            raise FileNotFoundError("MetaEditor_or_wrapper_not_found")

        if not os.access(executable_path, os.X_OK):
            raise PermissionError("MetaEditor_or_wrapper_not_executable")
    elif shutil.which(executable) is None:
        raise FileNotFoundError("MetaEditor_or_wrapper_not_found")

    return command


def _read_log(log_file):
    """Read the compiler log safely."""
    if not log_file.is_file():
        return ""

    try:
        return log_file.read_text(
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return ""


def _log_has_errors(log_text):
    """
    Detect compiler errors without treating warnings as failures.

    MetaEditor commonly writes lines such as:
        0 errors, 0 warnings
        2 errors, 1 warnings
    """
    import re

    patterns = (
        r"\b\d+\s+errors?\b",
        r"\b(error|fatal error)\b",
        r"\bcompilation failed\b",
    )

    for pattern in patterns:
        matches = re.findall(pattern, log_text, flags=re.IGNORECASE)

        if not matches:
            continue

        if pattern == r"\b\d+\s+errors?\b":
            for match in re.finditer(pattern, log_text, re.IGNORECASE):
                number = int(match.group(0).split()[0])
                if number > 0:
                    return True
        else:
            return True

    return False


def compile_ea(
    metaeditor,
    source,
    log_path,
    timeout=DEFAULT_TIMEOUT,
):
    """
    Compile an MQL5 source file.

    Returns a result dictionary containing:
        returncode
        log_path
        output_path
        success
        errors_detected
    """

    try:
        timeout = float(timeout)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid_compiler_timeout") from exc

    if not math.isfinite(timeout) or not 1 <= timeout <= MAX_TIMEOUT:
        raise ValueError("compiler_timeout_out_of_range")

    source_path = Path(source).expanduser().resolve(strict=True)

    if not source_path.is_file():
        raise FileNotFoundError("EA_source_file_not_found")

    if source_path.suffix.lower() != ".mq5":
        raise ValueError("EA_source_must_be_mq5")

    output_path = source_path.with_suffix(".ex5")

    log_file = Path(log_path).expanduser().resolve()
    log_file.parent.mkdir(parents=True, exist_ok=True)

    if log_file.exists():
        if log_file.is_dir() or log_file.is_symlink():
            raise ValueError("compiler_log_path_invalid")

        log_file.unlink()

    # Prevent a stale compiled file from being mistaken for this build.
    if output_path.exists():
        if output_path.is_dir() or output_path.is_symlink():
            raise ValueError("EA_output_path_invalid")

        output_path.unlink()

    command = _command_parts(metaeditor)

    command.extend([
        f"/compile:{source_path}",
        f"/log:{log_file}",
    ])

    started_at = time.time()

    try:
        result = subprocess.run(
            command,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
            check=False,
            close_fds=True,
        )

    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("EA_compilation_timed_out") from exc

    except OSError as exc:
        raise RuntimeError("EA_compiler_execution_failed") from exc

    log_text = _read_log(log_file)
    errors_detected = _log_has_errors(log_text)

    output_exists = (
        output_path.is_file()
        and not output_path.is_symlink()
    )

    output_is_fresh = False

    if output_exists:
        try:
            output_is_fresh = output_path.stat().st_mtime >= started_at - 2
        except OSError:
            output_is_fresh = False

    success = (
        result.returncode == 0
        and log_file.is_file()
        and not errors_detected
        and output_exists
        and output_is_fresh
    )

    return {
        "returncode": result.returncode,
        "log_path": str(log_file),
        "output_path": str(output_path),
        "success": success,
        "errors_detected": errors_detected,
    }
