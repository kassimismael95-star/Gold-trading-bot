
"""Secure MetaEditor compiler adapter, including Wine command wrappers."""

import os
import shlex
import shutil
import subprocess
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

    if any(not isinstance(part, str) or not part for part in command):
        raise ValueError("invalid_METAEDITOR_COMMAND")

    executable = command[0]

    if os.path.sep in executable or (
        os.path.altsep and os.path.altsep in executable
    ):
        if not Path(executable).is_file():
            raise FileNotFoundError("MetaEditor_or_wrapper_not_found")
    elif shutil.which(executable) is None:
        raise FileNotFoundError("MetaEditor_or_wrapper_not_found")

    return command


def compile_ea(metaeditor, source, log_path, timeout=DEFAULT_TIMEOUT):
    """Compile an MQL5 source file and return the existing result structure."""

    try:
        timeout = float(timeout)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid_compiler_timeout") from exc

    if not 1 <= timeout <= MAX_TIMEOUT:
        raise ValueError("compiler_timeout_out_of_range")

    source_path = Path(source).expanduser().resolve()

    if not source_path.is_file():
        raise FileNotFoundError("EA_source_file_not_found")

    if source_path.suffix.lower() != ".mq5":
        raise ValueError("EA_source_must_be_mq5")

    log_file = Path(log_path).expanduser().resolve()
    log_file.parent.mkdir(parents=True, exist_ok=True)

    # Remove an old log so the result cannot be confused with a previous build.
    log_file.unlink(missing_ok=True)

    command = _command_parts(metaeditor)

    command.extend([
        f"/compile:{source_path}",
        f"/log:{log_file}",
    ])

    try:
        result = subprocess.run(
            command,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("EA_compilation_timed_out") from exc
    except OSError as exc:
        raise RuntimeError("EA_compiler_execution_failed") from exc

    return {
        "returncode": result.returncode,
        "log_path": str(log_file),
        "success": result.returncode == 0 and log_file.is_file(),
    }
