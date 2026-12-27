"""A small SPT 5.0 game folder with the two files SPT patches, and what the official launcher does to it.

A plain import module, not a pytest plugin. The files are shaped like the real
ones: ``GameAssembly.dll`` keeps its size and takes its start and end from the
original, ``global-metadata.dat`` is supplied by the patch alone and grows.
"""

import ctypes
import errno
import json
import random
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final, NamedTuple

import pytest

from hdiff_builder import Cover, patch_parts
from pe_builder import build_synthetic_exe
from sptmod.core.errors import LaunchError
from sptmod.core.game_dir import detect_layout
from sptmod.core.hdiff import apply_patch, read_patch
from sptmod.core.launch import LAUNCH_LOG_FILE_NAME
from sptmod.core.launch.client_files import BACKUP_SUFFIX, prepare_client_files

BUILD: Final = "48982"
NEXT_BUILD: Final = "50000"
ASSEMBLY: Final = "GameAssembly.dll"
METADATA: Final = "EscapeFromTarkov_Data/il2cpp_data/Metadata/global-metadata.dat"
HWECHO: Final = "EscapeFromTarkov_Data/Plugins/x86_64/hwecho.dll"
PATCHES: Final = "SPT_Runtime/SPT_Data/Launcher/Patches/SPT-core"
CORE_CONFIG: Final = "SPT_Runtime/SPT_Data/configs/core.json"
SETTINGS: Final = "SPT_Runtime/user/Launcher/LauncherSettings.json"
LISTED: Final = "ConsistencyInfo"
MARKER: Final = "BepInEx/interop/assembly-hash.txt"
REMOVED: Final = (
    "BattlEye/BEService.exe",
    "Logs/log_1/application.log",
    "EscapeFromTarkov_BE.exe",
    "Uninstall.exe",
    "UnityCrashHandler64.exe",
    "WinPixEventRuntime.dll",
)
SIZE: Final = 4000
_random: Final = random.Random(48982)


class Release(NamedTuple):
    """The two game files of one client, as shipped or as one SPT version makes them."""

    assembly: bytes
    metadata: bytes


def patched_by(client: Release, seed: int) -> Release:
    """What the SPT version ``seed`` makes of ``client``."""
    chance = random.Random(seed)
    return Release(
        client.assembly[:64] + chance.randbytes(SIZE - 1064) + client.assembly[-1000:],
        chance.randbytes(len(client.metadata) + 60),
    )


CLIENT: Final = Release(_random.randbytes(SIZE), _random.randbytes(900))
NEXT_CLIENT: Final = Release(_random.randbytes(SIZE), _random.randbytes(900))
LARGER_CLIENT: Final = Release(_random.randbytes(SIZE + 500), _random.randbytes(950))
FIRST_SPT: Final = patched_by(CLIENT, 1)
SECOND_SPT: Final = patched_by(CLIENT, 2)


def make_delta(old: bytes, new: bytes, kept: bool) -> bytes:
    """The patch from ``old`` to ``new``, taking start and end from ``old`` when ``kept``."""
    covers = [Cover(0, 0, 64), Cover(len(old) - 1000, len(new) - 1000, 1000)] if kept else []
    return patch_parts(old, new, covers).encode()


@dataclass(frozen=True)
class ClientFolder:
    """A game folder and the few things the tests do to it."""

    root: Path

    def __truediv__(self, name: str) -> Path:
        """The file ``name`` of the folder."""
        return self.root / name

    def write(self, name: str, content: bytes) -> Path:
        """Write one file, making its folder; a file that is there is replaced, never changed."""
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.unlink(missing_ok=True)
        file.write_bytes(content)
        return file

    def install_client(self, client: Release, build: str = BUILD, *, listed: bool = True) -> None:
        """Copy the files of an untouched client over the folder, its file list only when ``listed``."""
        self.write("EscapeFromTarkov.exe", build_synthetic_exe(f"1.3.5.1-{build}-abc", "ProductVersion"))
        self.write(ASSEMBLY, client.assembly)
        self.write(METADATA, client.metadata)
        if listed:
            self.list_files(client, build)

    def list_files(self, client: Release, build: str = BUILD) -> None:
        """Write the file list of ``client``, its sums signed as the game writes them."""
        entries: list[object] = [
            {"Path": name.replace("/", "\\"), "Size": len(content), "Checksum": sum(content) - 2**32}
            for name, content in ((ASSEMBLY, client.assembly), (METADATA, client.metadata))
        ]
        self.write_list({"Version": f"1.3.5.1.{build}", "Entries": entries})

    def write_list(self, content: object) -> None:
        """Write the file list of the game with any content."""
        self.write(LISTED, json.dumps(content).encode())

    def install_spt(self, client: Release, patched: Release, build: str = BUILD) -> None:
        """Put the patches of an SPT version into the folder."""
        self.write(f"{PATCHES}/{ASSEMBLY}.delta", make_delta(client.assembly, patched.assembly, True))
        self.write(f"{PATCHES}/{METADATA}.delta", make_delta(client.metadata, patched.metadata, False))
        self.write(CORE_CONFIG, json.dumps({"compatibleTarkovVersion": f"1.3.5.1.{build}"}).encode())

    def prepare(self) -> bool:
        """Make the folder ready for a start."""
        return prepare_client_files(detect_layout(self.root))

    def refusal(self) -> str:
        """The message of a start that must be refused without changing a single file."""
        before = self.contents()
        with pytest.raises(LaunchError) as caught:
            self.prepare()
        assert self.contents() == before
        return str(caught.value)

    def files(self) -> Release:
        """The two game files as they are now."""
        return Release((self.root / ASSEMBLY).read_bytes(), (self.root / METADATA).read_bytes())

    def backups(self) -> Release:
        """The two originals that are kept."""
        return Release(
            (self.root / f"{ASSEMBLY}{BACKUP_SUFFIX}").read_bytes(),
            (self.root / f"{METADATA}{BACKUP_SUFFIX}").read_bytes(),
        )

    def drop_backups(self) -> None:
        """Delete both originals that are kept."""
        for name in (ASSEMBLY, METADATA):
            (self.root / f"{name}{BACKUP_SUFFIX}").unlink()

    def contents(self) -> dict[str, bytes]:
        """Every file of the folder with its content, the launch log left out."""
        return {
            file.relative_to(self.root).as_posix(): file.read_bytes()
            for file in self.root.rglob("*")
            if file.is_file() and file.name != LAUNCH_LOG_FILE_NAME
        }

    def log(self) -> str:
        """The launch log, empty when there is none."""
        file = self.root / LAUNCH_LOG_FILE_NAME
        return file.read_text(encoding="utf-8") if file.exists() else ""


type Change = Callable[[ClientFolder], object]


def write(name: str, content: bytes) -> Change:
    """Give one file another content."""

    def change(game: ClientFolder) -> None:
        game.write(name, content)

    return change


def delete(name: str) -> Change:
    """Take one file away."""

    def change(game: ClientFolder) -> None:
        (game / name).unlink()

    return change


class Disk:
    """The C library of the system, without its slow flush of everything all programs wrote."""

    def __init__(self) -> None:
        """Start with a disk that works."""
        self.works = True

    def load(self, name: str | None, **options: bool) -> "Disk":
        """Take the place of loading the library."""
        del name, options
        return self

    def syncfs(self, handle: int) -> int:
        """Answer like the system call."""
        del handle
        ctypes.set_errno(errno.EIO)
        return 0 if self.works else -1


def official_launcher(root: Path) -> None:
    """Clean up, restore and patch like ``GameHelper`` and ``FilePatcher`` of SPT's launcher."""
    for name in (*(entry.split("/", maxsplit=1)[0] for entry in REMOVED), LISTED, HWECHO):
        if (root / name).is_dir():
            shutil.rmtree(root / name)
        (root / name).unlink(missing_ok=True)
    patches = root / PATCHES
    deltas = list(patches.rglob("*.delta"))
    targets = {root / str(delta.relative_to(patches)).removesuffix(".delta"): delta for delta in deltas}
    for backup in root.rglob(f"*{BACKUP_SUFFIX}"):
        if backup.with_suffix("") not in targets:
            shutil.copyfile(backup, backup.with_suffix(""))
    for file, delta in targets.items():
        backup = Path(f"{file}{BACKUP_SUFFIX}")
        size = read_patch(delta).old_size
        if backup.exists() and backup.stat().st_size != size and file.stat().st_size == size:
            shutil.copyfile(file, backup)
        if not backup.exists():
            shutil.copyfile(file, backup)
        temporary = Path(f"{file}.spt-tmp")
        apply_patch(backup, delta, temporary)
        temporary.replace(file)
