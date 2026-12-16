"""The environment of the programs sptmod starts."""

import os
import sys
from pathlib import Path, PurePath
from typing import Final

_PYINSTALLER_PREFIXES: Final[tuple[str, ...]] = ("_PYI_", "_MEI", "PYINSTALLER_")


def child_environment() -> dict[str, str]:
    """Return the player's own environment, without what the packaged app added.

    PyInstaller and the AppImage launcher point search paths at the bundled
    libraries, which break programs that are not part of the bundle.
    """
    environment = dict(os.environ)
    if not getattr(sys, "frozen", False):
        return environment
    environment = {name: value for name, value in environment.items() if not name.startswith(_PYINSTALLER_PREFIXES)}
    if sys.platform == "win32":
        return environment
    environment.pop("LD_LIBRARY_PATH", None)
    original = environment.pop("LD_LIBRARY_PATH_ORIG", None)
    if original is not None:
        environment["LD_LIBRARY_PATH"] = original
    app_dir = environment.get("APPDIR")
    if app_dir and Path(sys.executable).resolve().is_relative_to(Path(app_dir).resolve()):
        return _without_entries_below(environment, app_dir)
    return environment


def _without_entries_below(environment: dict[str, str], folder: str) -> dict[str, str]:
    """Drop every path list entry at or below ``folder``, and each variable left empty by that."""
    cleaned: dict[str, str] = {}
    for name, value in environment.items():
        entries = value.split(":")
        kept = [entry for entry in entries if not PurePath(entry).is_relative_to(folder)]
        if len(kept) == len(entries):
            cleaned[name] = value
        elif any(kept):
            cleaned[name] = ":".join(kept)
    return cleaned
