"""Unpacking an SPT release for a new installation, and making sure that it is one."""

import zipfile
from pathlib import Path
from typing import Final

import py7zr
import py7zr.exceptions

from sptmod.core.archive import extract
from sptmod.core.errors import ArchiveError, InstallationFailedError
from sptmod.core.forge.download import dropping_unusable_download
from sptmod.core.game_dir import GameLayout
from sptmod.core.installation.copying import is_disk_full
from sptmod.core.sptrelease.apply import (
    essential_files,
    missing_from_release,
    release_files,
    required_client_build,
)
from sptmod.core.sptrelease.client import UNKNOWN_DATE, SptRelease
from sptmod.core.whitelist import RUNTIME_DIR_NAMES, is_il2cpp_dir
from sptmod.core.workspace import LOCK_FILE_NAME, UNFINISHED_DIR_NAME

# SPT 5.0 unpacks to 1.4 GB; far more than that is no SPT release.
_MOST_UNPACKED_BYTES: Final = 20 * 1000**3

# What sptmod keeps in a game folder itself. Neither a release nor the game may
# bring it along: the records in .git decide what is run and restored later.
RESERVED_NAMES: Final[frozenset[str]] = frozenset({".git", ".gitignore", LOCK_FILE_NAME, UNFINISHED_DIR_NAME})


def unpack_release(release: SptRelease, archive: Path, folder: Path) -> None:
    """Unpack ``archive`` into the empty ``folder`` and make sure it is the whole ``release``.

    A download that turns out to be unusable is forgotten, so the next attempt
    fetches it again.

    Raises:
        ArchiveError: the archive cannot be read, is far too large, holds
            something no release has, or is no complete SPT for the build of
            the game the release was published for.
        InstallationFailedError: the disk is full.
    """
    with dropping_unusable_download(archive.parent.name):
        if _unpacked_size(archive) > _MOST_UNPACKED_BYTES:
            raise ArchiveError(f"The download of SPT {release.version} is far too large to be an SPT release.")
        _extract(archive, folder)
        _refuse_foreign_content(release, folder)
        _refuse_incomplete(release, folder)


def _extract(archive: Path, folder: Path) -> None:
    """Unpack ``archive``; a full disk says nothing against the archive."""
    try:
        extract(archive, folder)
    except ArchiveError as error:
        if is_disk_full(error):
            raise InstallationFailedError(
                "The SPT release could not be unpacked: the disk is full. Make room, then continue."
            ) from error
        raise


def _unpacked_size(archive: Path) -> int:
    """Return how many bytes ``archive`` says it unpacks to."""
    try:
        if zipfile.is_zipfile(archive):
            with zipfile.ZipFile(archive) as zipped:
                return sum(member.file_size for member in zipped.infolist())
        with py7zr.SevenZipFile(archive) as packed:
            return sum(member.uncompressed for member in packed.list())
    except (zipfile.BadZipFile, py7zr.exceptions.ArchiveError, OSError) as error:
        raise ArchiveError(f"The downloaded SPT release {archive.name} cannot be read: {error}") from error


def _refuse_foreign_content(release: SptRelease, folder: Path) -> None:
    """Make sure the release brings no links and nothing that sptmod keeps itself."""
    for path in folder.rglob("*"):
        entry = path.relative_to(folder)
        is_reserved = path.name.casefold() == ".git" or entry.as_posix().casefold() in RESERVED_NAMES
        if is_reserved or path.is_symlink():
            raise ArchiveError(
                f"The download of SPT {release.version} holds something no SPT release has: {entry.as_posix()}."
            )


def _refuse_incomplete(release: SptRelease, folder: Path) -> None:
    """Make sure ``folder`` holds a whole SPT for the game the release was published for."""
    runtime = next((name for name in RUNTIME_DIR_NAMES if (folder / name).is_dir()), RUNTIME_DIR_NAMES[0])
    layout = GameLayout(root=folder, runtime_dir_name=runtime, is_il2cpp=is_il2cpp_dir(folder))
    files = release_files(folder, layout)
    present = {file.target for file in files}
    absent = [file.as_posix() for file in essential_files(layout) if file not in present]
    missing = [*missing_from_release(files, layout), *absent]
    if missing:
        raise ArchiveError(
            f"The download of SPT {release.version} is not a complete SPT release. "
            f"Missing or empty: {', '.join(missing)}."
        )
    # Without a build of its own the entry makes the unpacked release answer.
    unnamed = SptRelease(release.version, "", UNKNOWN_DATE, "", "", "", None)
    build = required_client_build(unnamed, folder)
    if build and build != release.client_build:
        raise ArchiveError(
            f"The download of SPT {release.version} is made for build {build} of Escape from Tarkov "
            f"instead of {release.client_build}."
        )
