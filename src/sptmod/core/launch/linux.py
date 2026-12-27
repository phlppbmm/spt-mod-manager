"""What the official SPT 5.0 launcher works out for a game that runs under Wine.

Rebuilt from its ``LinuxHelper.cs``, ``ConfigHelper.cs`` and ``Paths.cs``, so
SPT 5.0 starts without the launcher ever having run. That launcher is
Copyright (c) 2026 SPT; its NCSA licence is in ``licenses/SPT-Launcher.txt``.
"""

import os
import re
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Final

import platformdirs

from sptmod.core.child_environment import child_environment

# SPT 5.0 loads through these two DLLs in the game folder. Wine uses its own
# ones instead unless it is told to prefer those.
_GAME_DLLS: Final[tuple[str, ...]] = ("winhttp", "version")
# umu refuses a build without the manifest, and the manifest starts the program.
_UMU_FILES: Final[tuple[str, ...]] = ("toolmanifest.vdf", "proton")
_DLL_SEPARATORS: Final = re.compile(r"[, \t]+")


def with_game_dlls(overrides: str) -> str:
    """Return ``WINEDLLOVERRIDES`` with the DLLs of SPT 5.0 added, unless the player named them.

    The value is read the way Wine reads it: entries end at a semicolon and
    may name several DLLs, case and the ``.dll`` extension do not matter, a
    leading ``*`` means any folder, and an entry without ``=`` has no effect.
    """
    named = {
        name.lower().removeprefix("*").removesuffix(".dll")
        for entry in overrides.split(";")
        if "=" in entry
        for name in _DLL_SEPARATORS.split(entry.partition("=")[0])
    }
    added = [f"{dll}=n,b" for dll in _GAME_DLLS if dll not in named]
    return ";".join([part for part in [overrides.rstrip(";")] if part] + added)


def prefix_of(game_dir: Path) -> str:
    """Return the Wine prefix whose ``drive_c`` holds ``game_dir``, empty when it is in none.

    The path as given counts first, then the folder it leads to through links.
    """
    for path in (game_dir.absolute(), game_dir.resolve()):
        if "drive_c" in path.parts:
            return str(Path(*path.parts[: path.parts.index("drive_c")]))
    return ""


def umu_prefix() -> str:
    """Return the Wine prefix umu uses when nobody tells it one; it creates a missing one."""
    return child_environment().get("WINEPREFIX") or str(Path.home() / "Games" / "umu" / "umu-default")


def umu_program() -> str:
    """Return the full path of ``umu-run`` on the player's PATH, empty when it is not there."""
    found = shutil.which("umu-run", path=child_environment().get("PATH"))
    return os.path.abspath(found) if found else ""


def proton_builds(extra_folders: Sequence[str], *, roots: Sequence[Path] | None = None) -> list[Path]:
    """Return the installed Proton builds, the best choice first.

    That is the newest GE-Proton, the build the community guides name, then
    every other one by its version. Steam keeps other tools in the same
    folders, so only what umu can run counts.

    Args:
        extra_folders: Folders the player added in the official launcher.
        roots: The folders to search before those; by default the ones the
            official launcher knows.
    """
    folders: dict[str, Path] = {}
    for folder in [*(_proton_roots() if roots is None else roots), *map(Path, extra_folders)]:
        # Steam links one of its folders to another, which would list every build twice.
        folders.setdefault(os.path.realpath(folder), folder)
    builds = [
        marker.parent
        for folder in folders.values()
        for marker in folder.glob("*/compatibilitytool.vdf")
        if "LegacyRuntime" not in str(marker) and all((marker.parent / name).is_file() for name in _UMU_FILES)
    ]
    return sorted(builds, key=_preference, reverse=True)


def _preference(build: Path) -> tuple[bool, list[int], str]:
    """Rank a build by kind, then by the numbers in its name, so GE-Proton10-4 is above GE-Proton9-27."""
    name = build.name.lower()
    return name.startswith("ge-proton"), [int(number) for number in re.findall(r"[0-9]+", name)], name


def _proton_roots() -> list[Path]:
    """Return the folders Steam, umu, Lutris and Heroic keep Proton builds in."""
    home = Path.home()
    data = platformdirs.user_data_path()
    flatpak = home / ".var" / "app"
    lutris = (data / "lutris", flatpak / "net.lutris.Lutris" / "data" / "lutris")
    heroic = (
        platformdirs.user_config_path() / "heroic",
        flatpak / "com.heroicgameslauncher.hgl" / "config" / "heroic",
    )
    return [
        home / ".steam" / "steam" / "compatibilitytools.d",
        Path("/usr/share/steam/compatibilitytools.d"),
        data / "Steam" / "compatibilitytools.d",
        flatpak / "com.valvesoftware.Steam" / "data" / "Steam" / "compatibilitytools.d",
        home / "snap" / "steam" / "common" / ".steam" / "root" / "compatibilitytools.d",
        data / "umu" / "compatibilitytools",
        *(folder / "runners" / kind for folder in lutris for kind in ("wine", "proton")),
        *(folder / "tools" / "proton" for folder in heroic),
    ]
