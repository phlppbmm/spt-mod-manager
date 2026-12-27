"""Copying the player's own game, sharing its data where the file system can.

The original is only ever read. A copy that was cut off continues with the next
call: a file stands under its name only when it is complete and on the disk, so
whatever has the size and the time of the original is done.
"""

import errno
import os
import stat
import sys
import tempfile
import time
from collections.abc import Callable, Collection, Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from sptmod.core import durable
from sptmod.core.errors import InstallationFailedError, InstallationTargetError, LiveClientError
from sptmod.core.models import Progress

if sys.platform == "win32":
    import shutil
else:
    import fcntl

_LOGS_DIR_NAME: Final = "logs"
_LOGS_PREFIX: Final = f"{_LOGS_DIR_NAME}/"
_BACKUP_SUFFIX: Final = ".bak"
_DRAFT_SUFFIX: Final = ".part"
_CHUNK_BYTES: Final = 4 * 1024 * 1024
_SMALL_FILE_BYTES: Final = 1024 * 1024
_REPORT_SECONDS: Final = 1.0
# exFAT and FAT keep times in steps of up to two seconds.
_TIME_STEP_NS: Final = 2_000_000_000
# The FICLONE request of linux/fs.h: let a file share the data of another one.
_FICLONE: Final = 0x40049409


@dataclass(frozen=True)
class CopyPlan:
    """What is copied from the player's own game.

    Attributes:
        source: The folder of the game.
        files: The files to copy, relative to ``source``.
        sizes: The size of each file in bytes, in the order of ``files``.
    """

    source: Path
    files: tuple[Path, ...]
    sizes: tuple[int, ...]

    @property
    def size(self) -> int:
        """The number of bytes of all files together."""
        return sum(self.sizes)


def plan_copy(source: Path, skipped: Collection[str] = ()) -> CopyPlan:
    """Return what to copy from ``source``: everything but logs, backups and ``skipped``.

    Args:
        source: The folder of the player's own game.
        skipped: Files to leave out, relative to ``source``, separated by
            ``/`` and in any casing.

    Raises:
        LiveClientError: the folder cannot be read, or holds a link, which
            could lead anywhere.
    """
    left_out = frozenset({_LOGS_DIR_NAME, *(name.casefold() for name in skipped)})
    try:
        found = list(_files(source, source, left_out))
    except OSError as error:
        raise LiveClientError(f"The game in {source} cannot be read: {plain_reason(error)}.") from error
    return CopyPlan(source, tuple(file for file, _ in found), tuple(size for _, size in found))


def shares_data(source: Path, target: Path) -> bool:
    """Return whether files copied from ``source`` to ``target`` can share their data.

    Tried with a file that has no name and goes by itself, in the nearest
    folder of ``target`` that exists. Windows does not tell whether a copy
    shares data, so there the answer is no and a copy may take less space than
    expected.

    Raises:
        InstallationTargetError: ``target`` and the game lie in one another.
        LiveClientError: the game holds a link.
    """
    refuse_overlap(source, target)
    if sys.platform == "win32":
        return False
    try:
        sample = next((file for file, size in _files(source, source) if 0 < size <= _SMALL_FILE_BYTES), None)
        if sample is None:
            return False
        place = next(folder for folder in (target, *target.parents) if folder.exists())
        with (source / sample).open("rb") as original, tempfile.TemporaryFile(dir=place) as trial:
            fcntl.ioctl(trial.fileno(), _FICLONE, original.fileno())
    except OSError:
        return False
    return True


def copy_client(plan: CopyPlan, target: Path, progress: Progress | None, check: Callable[[], None]) -> None:
    """Copy the files of ``plan`` to ``target``, going on where an earlier call stopped.

    ``check`` is called before every file and at least every 16 MiB and stops
    the copy by raising. On Windows a file is copied by the system in one go,
    so there it is called between the files only.

    Raises:
        InstallationTargetError: ``target`` and the game lie in one another.
        InstallationFailedError: the disk is full, a file cannot be read or
            written, or the game changed since it was planned.
    """
    refuse_overlap(plan.source, target)
    report = _Report(plan.size, progress)
    originals: list[os.stat_result] = []
    for file, size in zip(plan.files, plan.sizes, strict=True):
        check()
        original = _look_at(plan.source, file)
        if original.st_size != size:
            raise _changed(file)
        originals.append(original)
        try:
            if _is_there(target / file, original):
                report.advance(size)
            else:
                _copy_file(plan.source / file, target / file, original, _Watch(report, check))
        except _CutOffError:
            raise _changed(file) from None
        except OSError as error:
            raise InstallationFailedError(
                f"{file} could not be copied to {target}: {plain_reason(error)}."
            ) from error
    for file, original in zip(plan.files, originals, strict=True):
        if _identity(_look_at(plan.source, file)) != _identity(original):
            raise _changed(file)
    try:
        target.mkdir(parents=True, exist_ok=True)
        durable.flush(target)
    except OSError as error:
        raise InstallationFailedError(f"The copy in {target} could not be saved: {plain_reason(error)}.") from error


def refuse_overlap(source: Path, target: Path) -> None:
    """Make sure the game in ``source`` and the new installation in ``target`` do not lie in one another.

    Folders are compared by what they are and not by their paths: a mounted
    folder or another casing leads to the same one under another path.

    Raises:
        InstallationTargetError: they do.
    """
    game, place = _folders_up(source), _folders_up(target)
    if game.get(source.resolve()) in place.values() or place.get(target.resolve()) in game.values():
        raise InstallationTargetError(
            f"The new installation in {target} and your own game in {source} must not lie in one another. "
            f"Choose another folder."
        )


def is_left_out(file: str) -> bool:
    """Return whether ``file``, relative to the game and with ``/``, is a log or a backup no copy contains."""
    name = file.casefold()
    return name.startswith(_LOGS_PREFIX) or name.endswith(_BACKUP_SUFFIX)


def is_disk_full(error: BaseException | None) -> bool:
    """Return whether ``error`` or what caused it is a disk without space."""
    while error is not None:
        if isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.EDQUOT):
            return True
        error = error.__cause__
    return False


def plain_reason(error: OSError) -> str:
    """Return in words a player understands why the system refused something."""
    if is_disk_full(error):
        return "the disk is full"
    if error.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        return "access is not allowed, or another program is using it"
    if error.errno == errno.EFBIG:
        return "the file is too big for this disk"
    return error.strerror or str(error)


class _CutOffError(Exception):
    """A copied file does not have the size the original had."""


class _Report:
    """Tells the player how much is copied, once per percent or per second."""

    def __init__(self, size: int, progress: Progress | None) -> None:
        self._size = size
        self._progress = progress
        self._copied = 0
        self._percent = -1
        self._told = 0.0
        self.advance(0)

    def advance(self, count: int) -> None:
        """Count ``count`` more bytes as copied."""
        self._copied += count
        percent = self._copied * 100 // self._size if self._size else 100
        now = time.monotonic()
        if self._progress is None or (percent == self._percent and now - self._told < _REPORT_SECONDS):
            return
        self._percent = percent
        self._told = now
        self._progress(
            step="copy",
            percent=percent,
            message=f"Copying the game: {self._copied / 1e9:.1f} of {self._size / 1e9:.1f} GB",
        )


@dataclass(frozen=True)
class _Watch:
    """What happens while a file is copied: counting its bytes and looking for a cancellation."""

    report: _Report
    check: Callable[[], None]


def _files(folder: Path, source: Path, left_out: Collection[str] = ()) -> Iterator[tuple[Path, int]]:
    """Yield every file below ``folder`` that is copied, relative to ``source``, with its size.

    The order is fixed: a file named like the draft of another one comes after it.
    """
    for path in sorted(folder.iterdir()):
        file = path.relative_to(source)
        name = file.as_posix().casefold()
        if name in left_out:
            continue
        is_link = path.is_symlink() or path.is_junction()
        if path.is_dir() and not is_link:
            yield from _files(path, source, left_out)
        elif not name.endswith(_BACKUP_SUFFIX):
            if is_link or not path.is_file():
                raise LiveClientError(
                    f"The game in {source} cannot be copied: {file} is a link to another place or no ordinary file."
                )
            yield file, path.stat().st_size


def _folders_up(path: Path) -> dict[Path, tuple[int, int]]:
    """Return what identifies ``path`` and every folder above it, as far as they exist."""
    real = path.resolve()
    found: dict[Path, tuple[int, int]] = {}
    for folder in (real, *real.parents):
        with suppress(FileNotFoundError, NotADirectoryError):
            state = folder.stat()
            found[folder] = (state.st_dev, state.st_ino)
    return found


def _look_at(source: Path, file: Path) -> os.stat_result:
    """Return size and time of a file of the game."""
    try:
        return (source / file).stat()
    except FileNotFoundError:
        raise _changed(file) from None
    except OSError as error:
        raise InstallationFailedError(f"{file} in {source} cannot be read: {plain_reason(error)}.") from error


def _identity(state: os.stat_result) -> tuple[int, int]:
    """Return what changes when a file is written."""
    return state.st_size, state.st_mtime_ns


def _changed(file: Path) -> InstallationFailedError:
    """Return the error for a game that is no longer the one that was planned."""
    return InstallationFailedError(
        f"The game changed while it was being copied ({file}). Let its update finish, then try again."
    )


def _is_there(place: Path, original: os.stat_result) -> bool:
    """Return whether ``place`` holds the complete copy of a file."""
    try:
        copy = place.stat()
    except FileNotFoundError:
        return False
    return copy.st_size == original.st_size and abs(copy.st_mtime_ns - original.st_mtime_ns) <= _TIME_STEP_NS


def _copy_file(source: Path, place: Path, original: os.stat_result, watch: _Watch) -> None:
    """Write the copy next to its place and move it there once it is complete and on the disk."""
    draft = place.with_name(f"{place.name}{_DRAFT_SUFFIX}")
    place.parent.mkdir(parents=True, exist_ok=True)
    try:
        is_shared = _fill(source, draft, original.st_size, watch)
        if draft.stat().st_size != original.st_size:
            raise _CutOffError
        os.utime(draft, ns=(original.st_atime_ns, original.st_mtime_ns))
        if not is_shared:
            with draft.open("rb+") as handle:
                os.fsync(handle.fileno())
        os.replace(draft, place)
    except BaseException:
        with suppress(OSError):
            draft.unlink()
        raise


def _fill(source: Path, draft: Path, size: int, watch: _Watch) -> bool:
    """Write the content of ``source`` to ``draft``, returning whether both share their data."""
    if sys.platform == "win32":
        # A draft left behind may be read-only like its original.
        with suppress(FileNotFoundError):
            os.chmod(draft, stat.S_IREAD | stat.S_IWRITE)
        shutil.copy2(source, draft)
        os.chmod(draft, stat.S_IREAD | stat.S_IWRITE)
        watch.report.advance(size)
        return False
    with source.open("rb") as original, draft.open("wb") as copy:
        try:
            fcntl.ioctl(copy.fileno(), _FICLONE, original.fileno())
        except OSError:
            left = size
            while chunk := original.read(min(_CHUNK_BYTES, left)):
                copy.write(chunk)
                left -= len(chunk)
                watch.report.advance(len(chunk))
                watch.check()
            return False
    watch.report.advance(size)
    return True
