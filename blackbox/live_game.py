"""Synthetic live Escape from Tarkov folders and the places a computer keeps them.

A live game is the player's own one, which a new SPT installation is copied
from. It names its version in the executable and in a true ``ConsistencyInfo``,
has a few files big enough that a copy takes a moment, and next to them lies
what a copy leaves out.
"""

import json
import os
import re
import stat
import tempfile
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from blackbox.archives import bulk, library
from blackbox.client_files import ASSEMBLY, ORIGINALS
from blackbox.layouts import SPT_41, SPT_50
from blackbox.pe import build_executable

# The version of the game that goes with the build of an SPT series.
_GAME_VERSIONS = {SPT_41.client_build: f"{SPT_41.game_version}.5", SPT_50.client_build: SPT_50.game_version}

BUNDLES = "EscapeFromTarkov_Data/StreamingAssets/Windows"
BUNDLE_SIZE = 9 * 1024 * 1024
BUNDLE_NAMES = ("customs.bundle", "factory.bundle", "shoreline.bundle", "woods.bundle")

# What lies in the folder and is no part of a new installation.
LEFT_OUT = ("Logs/log_2026.12.27/application.log", "EscapeFromTarkov_Data/globalgamemanagers.bak")

_MEMORY = Path("/dev/shm")
_STEAM_APP = "3932890"
_LAUNCHER_KEY = r"Software\\Wow6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\EscapeFromTarkov"


@dataclass(frozen=True)
class Seen:
    """Everything about one file or folder that shows it was written to."""

    mode: int
    size: int
    changed: int
    content: bytes


type Fingerprint = Mapping[str, Seen]


@dataclass(frozen=True)
class LiveGame:
    """One live game on disk."""

    root: Path

    def files(self) -> dict[str, bytes]:
        """Return every file a new installation takes over, keyed by relative path."""
        return {
            path.relative_to(self.root).as_posix(): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file() and path.relative_to(self.root).as_posix() not in LEFT_OUT
        }

    def update(self, build: str, files: Mapping[str, bytes]) -> None:
        """Bring the game to ``build`` with ``files`` new or replaced, as its launcher does."""
        _write(self.root, {**_programs(build), **files})
        _write_consistency(self.root, build)


def build_live_game(root: Path, build: str = SPT_41.client_build) -> LiveGame:
    """Write a live game of ``build`` into the new folder ``root``."""
    root.mkdir(parents=True)
    bundles = {f"{BUNDLES}/{name}": bulk(BUNDLE_SIZE, seed) for seed, name in enumerate(BUNDLE_NAMES)}
    data = "EscapeFromTarkov_Data"
    _write(
        root,
        {
            **_programs(build),
            **bundles,
            "UnityPlayer.dll": library("unity"),
            "BattlEye/BEClient_x64.dll": library("battleye"),
            f"{data}/globalgamemanagers": b"\x00\x01managers",
            f"{data}/empty.resource": b"",
        },
    )
    _write_consistency(root, build)
    _write(root, dict.fromkeys(LEFT_OUT, b"left behind"))
    # Old enough that no later write can carry the same time.
    for path in (*root.rglob("*"), root):
        os.utime(path, (1_750_000_000, 1_750_000_000))
    return LiveGame(root)


@contextmanager
def folder_elsewhere(fallback: Path) -> Generator[Path]:
    """Lend a folder on another file system than ``fallback``, or one in there when there is no other.

    Copies within one file system can share their data and are then done
    before anything can happen in the middle of them.
    """
    place = _MEMORY if os.access(_MEMORY, os.W_OK) else fallback
    with tempfile.TemporaryDirectory(dir=place, prefix="sptmod-blackbox-") as folder:
        yield Path(folder)


def fingerprint(root: Path) -> Fingerprint:
    """Return mode, size, time and content of ``root`` and everything below it, links not followed."""
    found: dict[str, Seen] = {}
    for path in (root, *root.rglob("*")):
        state = path.lstat()
        content = path.read_bytes() if stat.S_ISREG(state.st_mode) else b""
        found[path.relative_to(root).as_posix()] = Seen(state.st_mode, state.st_size, state.st_mtime_ns, content)
    return found


def assert_untouched(root: Path, before: Fingerprint) -> None:
    """Assert that nothing below ``root`` was written, added, removed or given another mode or time."""
    after = fingerprint(root)
    touched = sorted(name for name in {*before, *after} if before.get(name) != after.get(name))
    assert not touched, f"{root} was changed: {touched}"


def steam_library_game(home: Path, library_root: Path, build: str = SPT_41.client_build) -> LiveGame:
    """Install a live game through the Steam of ``home``, in the library ``library_root`` on another disk."""
    game = build_live_game(library_root / "steamapps/common/Escape from Tarkov/build", build)
    manifest = library_root / f"steamapps/appmanifest_{_STEAM_APP}.acf"
    manifest.write_text(
        f'"AppState"\n{{\n\t"appid"\t\t"{_STEAM_APP}"\n\t"installdir"\t\t"Escape from Tarkov"\n}}\n', encoding="utf-8"
    )
    apps = home / ".local/share/Steam/steamapps"
    apps.mkdir(parents=True)
    libraries = (home / ".local/share/Steam", library_root)
    entries = "".join(f'\t"{index}"\n\t{{\n\t\t"path"\t\t"{path}"\n\t}}\n' for index, path in enumerate(libraries))
    (apps / "libraryfolders.vdf").write_text(f'"libraryfolders"\n{{\n{entries}}}\n', encoding="utf-8")
    return game


def wine_prefix_game(prefix: Path, build: str = SPT_41.client_build) -> LiveGame:
    """Install a live game with its own launcher in the Wine prefix ``prefix``."""
    drive = prefix / "drive_c"
    game = build_live_game(drive / "Battlestate Games/Escape from Tarkov", build)
    (prefix / "dosdevices").mkdir()
    (prefix / "dosdevices/c:").symlink_to("../drive_c")
    (prefix / "system.reg").write_text(
        "WINE REGISTRY Version 2\n\n"
        f"[{_LAUNCHER_KEY}] 1766800000\n"
        '"DisplayName"="Escape from Tarkov"\n'
        r'"InstallLocation"="C:\\Battlestate Games\\Escape from Tarkov"' + "\n",
        encoding="utf-8",
    )
    return game


def _programs(build: str) -> dict[str, bytes]:
    """Return the files that differ from build to build."""
    version = _version(build)
    line = version.rpartition(".")[0]
    strings = {"ProductVersion": f"{line}-{build}.36018", "FileVersion": "2022.3.43.1"}
    if build == SPT_41.client_build:
        code = {"EscapeFromTarkov_Data/Managed/Assembly-CSharp.dll": library(f"game {build}")}
    else:
        code = ORIGINALS if build == SPT_50.client_build else {ASSEMBLY: library(f"game {build}")}
    return {"EscapeFromTarkov.exe": build_executable(strings), **code}


def _version(build: str) -> str:
    return f"{_GAME_VERSIONS.get(build, '1.4.0.0')}.{build}"


def _write(root: Path, files: Mapping[str, bytes]) -> None:
    for name, content in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)


def _write_consistency(root: Path, build: str) -> None:
    """Describe the files of the game as they are now: true sizes and byte sums.

    The file lists itself as well, with a size it does not have, as in every real game.
    """
    entries = [
        {
            "Path": re.sub("/", r"\\", path.relative_to(root).as_posix()),
            "Size": path.stat().st_size,
            "Checksum": (sum(path.read_bytes()) + 2**31) % 2**32 - 2**31,
            "IsCritical": path.suffix == ".exe",
        }
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.name != "ConsistencyInfo" and path.relative_to(root).as_posix() not in LEFT_OUT
    ]
    entries.append({"Path": "ConsistencyInfo", "Size": 1, "Checksum": 1, "IsCritical": True})
    (root / "ConsistencyInfo").write_text(json.dumps({"Version": _version(build), "Entries": entries}), "utf-8")
