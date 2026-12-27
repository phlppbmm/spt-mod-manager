"""What the files an SPT 5.0 game writes while it starts tell about that start."""

from pathlib import Path
from typing import Final

from sptmod.core.errors import NotAGameDirError
from sptmod.core.game_dir import detect_layout

# BepInEx generates libraries from the game before it lets it run, and writes
# this file last.
_GENERATED_FILES_MARK: Final = Path("BepInEx/interop/assembly-hash.txt")
_LOADER_LOG: Final = Path("tushonka.log")
_BEPINEX_LOG: Final = Path("BepInEx/LogOutput.log")


def files_missing(path: Path) -> bool:
    """Return whether the game at ``path`` still has to generate its files, which takes minutes."""
    return _is_spt5(path) and not (path / _GENERATED_FILES_MARK).exists()


def progress_of_start(path: Path, started_at: float) -> str:
    """Say how far the SPT 5.0 game started at ``started_at`` got, empty for an older SPT."""
    if not _is_spt5(path):
        return ""
    if not _written_since(path / _LOADER_LOG, started_at):
        return "The game wrote no new tushonka.log, so version.dll was not loaded."
    if not _written_since(path / _BEPINEX_LOG, started_at):
        return (
            "The game wrote tushonka.log but no new BepInEx/LogOutput.log, so it stopped after "
            "version.dll was loaded and before BepInEx started."
        )
    return "The game got as far as BepInEx."


def _is_spt5(path: Path) -> bool:
    """Return whether ``path`` holds SPT 5.0 or newer, also when it is no game directory."""
    try:
        return detect_layout(path).is_il2cpp
    except NotAGameDirError:
        return False


def _written_since(file: Path, moment: float) -> bool:
    """Return whether ``file`` exists and was last written at ``moment`` or later."""
    try:
        return file.stat().st_mtime >= moment
    except OSError:
        return False
