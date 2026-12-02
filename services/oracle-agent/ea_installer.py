
"""Safely install the Gold Scalper EA into an isolated MT5 terminal."""

import os
import re
import shutil
import stat
import tempfile
from pathlib import Path


SUPPORTED_EXTENSIONS = {".mq5", ".mqh", ".ex5"}
SAFE_FOLDER_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _is_within(path: Path, parent: Path) -> bool:
    """Return True when path is contained inside parent."""
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _ensure_real_directory(path: Path, boundary: Path) -> None:
    """Create a directory while rejecting symbolic-link path components."""
    path = Path(os.path.abspath(path))
    boundary = Path(os.path.abspath(boundary))

    if not _is_within(path, boundary):
        raise ValueError("directory_escapes_allowed_boundary")

    relative = path.relative_to(boundary)
    current = boundary

    if current.is_symlink():
        raise ValueError("directory_must_not_be_a_symlink")

    if not current.exists():
        raise FileNotFoundError("directory_boundary_not_found")

    if not current.is_dir():
        raise NotADirectoryError("directory_boundary_invalid")

    for component in relative.parts:
        current = current / component

        if current.is_symlink():
            raise ValueError("symbolic_link_directory_not_allowed")

        if current.exists():
            if not current.is_dir():
                raise NotADirectoryError("directory_component_invalid")
        else:
            current.mkdir()

        if current.is_symlink():
            raise ValueError("symbolic_link_directory_not_allowed")


def _copy_file_atomically(source: Path, target: Path) -> None:
    """Copy one regular file using a temporary file and atomic replacement."""
    if source.is_symlink():
        raise ValueError("EA_source_file_must_not_be_a_symlink")

    source_stat = source.stat(follow_symlinks=False)

    if not stat.S_ISREG(source_stat.st_mode):
        raise ValueError("EA_source_must_be_a_regular_file")

    if target.is_symlink():
        raise ValueError("EA_destination_file_must_not_be_a_symlink")

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".ea-install-",
        suffix=target.suffix,
        dir=str(target.parent),
    )

    try:
        with os.fdopen(descriptor, "wb") as destination_file:
            with source.open("rb") as source_file:
                shutil.copyfileobj(source_file, destination_file)

            destination_file.flush()
            os.fsync(destination_file.fileno())

        shutil.copystat(source, temporary_name, follow_symlinks=False)

        if target.is_symlink():
            raise ValueError("EA_destination_file_must_not_be_a_symlink")

        os.replace(temporary_name, target)

    except Exception:
        try:
            os.unlink(temporary_name)
        except OSError:
            pass
        raise


def install_ea(
    source_expert_dir,
    terminal_data_dir,
    ea_name="GoldScalper",
):
    """
    Install supported EA files into one isolated MT5 terminal.

    Preserves nested directory structure so that relative .mqh includes
    continue to work.

    Existing supported files are replaced individually and atomically.
    Symbolic links and unsupported file types are not installed.

    Returns:
        str: Absolute path to the installed EA folder.
    """

    if not isinstance(ea_name, str):
        raise ValueError("invalid_ea_folder_name")

    if not SAFE_FOLDER_NAME.fullmatch(ea_name):
        raise ValueError("invalid_ea_folder_name")

    source = Path(source_expert_dir).expanduser().resolve(strict=True)
    terminal_root = Path(terminal_data_dir).expanduser().resolve(strict=True)

    if not source.is_dir():
        raise NotADirectoryError("EA_source_directory_not_found")

    if not terminal_root.is_dir():
        raise NotADirectoryError("MT5_terminal_directory_not_found")

    experts_root = terminal_root / "MQL5" / "Experts"

    _ensure_real_directory(experts_root, terminal_root)

    destination = experts_root / ea_name

    _ensure_real_directory(destination, experts_root)

    installed = []
    has_executable = False

    # Recursively discover supported files without following directory links.
    for current_root, directories, filenames in os.walk(
        source,
        topdown=True,
        followlinks=False,
    ):
        current_path = Path(current_root)

        directories[:] = [
            name
            for name in directories
            if not (current_path / name).is_symlink()
        ]

        for filename in filenames:
            source_file = current_path / filename

            if source_file.is_symlink():
                continue

            if source_file.suffix.lower() not in SUPPORTED_EXTENSIONS:
                continue

            relative_path = source_file.relative_to(source)
            target = destination / relative_path

            if not _is_within(target, destination):
                raise ValueError("EA_file_destination_escapes_install_folder")

            _ensure_real_directory(target.parent, destination)

            _copy_file_atomically(source_file, target)

            installed.append(str(relative_path))

            if source_file.suffix.lower() in {".mq5", ".ex5"}:
                has_executable = True

    if not installed:
        raise FileNotFoundError(
            "No supported .mq5, .mqh, or .ex5 EA files found"
        )

    if not has_executable:
        raise FileNotFoundError(
            "No executable EA source (.mq5) or compiled EA (.ex5) found"
        )

    return str(destination)
