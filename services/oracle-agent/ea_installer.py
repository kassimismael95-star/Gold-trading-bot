
"""Safely install the Gold Scalper EA into an isolated MT5 terminal."""

import os
import re
import shutil
import tempfile
from pathlib import Path


SUPPORTED_EXTENSIONS = {".mq5", ".mqh", ".ex5"}
SAFE_FOLDER_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _is_within(path, parent):
    """Check whether a resolved path is contained inside another path."""
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def install_ea(source_expert_dir, terminal_data_dir, ea_name="GoldScalper"):
    """Install supported EA files into one isolated terminal's Experts folder.

    Existing EA files are replaced atomically. Symbolic links and unsupported
    file types are ignored. The function returns the installed expert folder.
    """

    if not isinstance(ea_name, str) or not SAFE_FOLDER_NAME.fullmatch(ea_name):
        raise ValueError("invalid_ea_folder_name")

    source = Path(source_expert_dir).expanduser().resolve()
    terminal_root = Path(terminal_data_dir).expanduser().resolve()

    if not source.is_dir():
        raise FileNotFoundError("EA_source_directory_not_found")

    if not terminal_root.is_dir():
        raise FileNotFoundError("MT5_terminal_directory_not_found")

    experts_root = (terminal_root / "MQL5" / "Experts").resolve()

    if not _is_within(experts_root, terminal_root):
        raise ValueError("MT5_experts_directory_escapes_terminal")

    destination = (experts_root / ea_name).resolve()

    if not _is_within(destination, experts_root):
        raise ValueError("EA_destination_escapes_experts_directory")

    experts_root.mkdir(parents=True, exist_ok=True)
    destination.mkdir(parents=True, exist_ok=True)

    installed = []

    for source_file in source.iterdir():
        # Never follow source symlinks.
        if source_file.is_symlink() or not source_file.is_file():
            continue

        if source_file.suffix.lower() not in SUPPORTED_EXTENSIONS:
            continue

        target = destination / source_file.name

        if target.is_symlink():
            raise ValueError("EA_destination_file_must_not_be_a_symlink")

        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".ea-install-",
            suffix=source_file.suffix,
            dir=str(destination),
        )
        os.close(descriptor)

        try:
            shutil.copy2(source_file, temporary_name)
            os.replace(temporary_name, target)
        except Exception:
            try:
                os.unlink(temporary_name)
            except OSError:
                pass
            raise

        installed.append(source_file.name)

    if not installed:
        raise FileNotFoundError(
            "No supported .mq5, .mqh, or .ex5 EA files found"
        )

    return str(destination)
