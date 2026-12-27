"""Fetching the mod files ("bundles") the server has and this machine lacks.

The client of SPT 5.0 leaves that to its launcher. The rules of what counts as
present and the places are the ones of its ``BundleHelper.cs``.

The list comes from the server, which may be another player's machine. Every
name in it is checked before the first file is fetched, nothing is read or
written outside the cache and the bundles of the named mod, and a file is only
kept when size and checksum are the announced ones.
"""

import os
import re
import shutil
import zlib
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Final, TypeGuard

from sptmod.core import sptserver
from sptmod.core.errors import LaunchError
from sptmod.core.game_dir import GameLayout
from sptmod.core.launch.state import log
from sptmod.core.models import Json, Progress

BUNDLES_STEP: Final = "bundles"
_CACHE: Final = Path("user/cache/bundles")
_PARTIAL_NAME: Final = ".sptmod-part"
_ATTEMPTS: Final = 3
_CHECKSUM_LIMIT: Final = 1 << 32
_STEP: Final = 1 << 20
_MEGABYTE: Final = 1_000_000
# .NET counts write times in steps of 100 ns since the year 1.
_EPOCH_TICKS: Final = 621_355_968_000_000_000
_NANOSECONDS_PER_TICK: Final = 100
# What no file on Windows can be called, where the name would mean something else.
_FORBIDDEN: Final = re.compile(
    r'[<>:"\\|?*\x00-\x1f\x7f\ud800-\udfff]|[. ]$|'
    r"^(con|prn|aux|nul|conin\$|conout\$|(com|lpt)[0-9\u00b9\u00b2\u00b3]) *(\.|$)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class _Bundle:
    """One file of the server's list, its names checked and split into their parts."""

    name: str
    parts: tuple[str, ...]
    mod_parts: tuple[str, ...]
    checksum: int
    size: int
    modified_ticks: int


def fetch_bundles(layout: GameLayout, base_url: str, progress: Progress) -> None:
    """Fetch every mod file the server at ``base_url`` lists and this machine lacks.

    Raises:
        LaunchError: The list cannot be read or names something it must not, a
            file does not arrive whole, or it cannot be stored.
    """
    progress(BUNDLES_STEP, 0, "Checking the mod files of the server")
    bundles = [_bundle(entry) for entry in sptserver.bundle_list(base_url)]
    runtime = layout.root / layout.runtime_dir
    try:
        missing = [(bundle, target) for bundle in bundles if (target := _missing(runtime, bundle)) is not None]
        needed = sum(bundle.size for bundle, _ in missing)
        free = shutil.disk_usage(layout.root).free
        if free < needed:
            raise LaunchError(
                f"The mod files of the server need {needed // _MEGABYTE + 1} MB of free space in {layout.root}, "
                f"but only {free // _MEGABYTE} MB are left. Free some space and try again."
            )
        done = 0
        for number, (bundle, target) in enumerate(missing, start=1):
            what = f"Loading mod file {number} of {len(missing)} from the server: {bundle.name}"
            _fetch(layout.root, base_url, bundle, target, _Meter(progress, what, done, needed, bundle.size))
            done += bundle.size
    except OSError as error:
        raise LaunchError(
            f"The mod files of the server cannot be stored: {error}. Make sure that the game folder can be written, "
            f"then try again."
        ) from error
    if missing:
        log(layout.root, f"Loaded {len(missing)} mod files from the server.")
    progress(BUNDLES_STEP, 100, "The mod files are ready")


class _Meter:
    """Reports how much of one file is here, a megabyte at a time and never backwards."""

    def __init__(self, progress: Progress, what: str, done: int, total: int, size: int) -> None:
        """Start at ``done`` of ``total`` bytes with a file of ``size``."""
        self._progress = progress
        self._what = what
        self._done = done
        self._total = max(total, 1)
        self._size = size
        self._reported = -1

    def show(self, received: int) -> None:
        """Report that ``received`` bytes of the file are here."""
        if received // _MEGABYTE <= self._reported:
            return
        self._reported = received // _MEGABYTE
        amount = f" ({self._reported} of {-(-self._size // _MEGABYTE)} MB)" if self._size > _MEGABYTE else ""
        self._progress(BUNDLES_STEP, 100 * (self._done + received) // self._total, f"{self._what}{amount}")


def _is_count(value: Json) -> TypeGuard[int]:
    """Return whether ``value`` is a whole number that is not negative."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _bundle(entry: Json) -> _Bundle:
    """Read one entry of the server's list.

    Raises:
        LaunchError: It is incomplete, or a name could lead somewhere else.
    """
    fields = entry if isinstance(entry, dict) else {}
    name, mod_path = fields.get("FileName"), fields.get("ModPath", "")
    checksum, size, ticks = fields.get("Crc"), fields.get("Size"), fields.get("ModifiedUtcTicks", 0)
    if isinstance(name, str) and isinstance(mod_path, str) and _is_count(checksum) and _is_count(size):
        parts = tuple(name.split("/"))
        # The folder of a mod is written the way the system of the server does, often with a "." in front.
        folder = mod_path.replace("\\", "/").removesuffix("/")
        mod_parts = tuple(part for part in folder.split("/") if part != ".") if folder else ()
        is_harmless = not any(not part or _FORBIDDEN.search(part) for part in (*parts, *mod_parts))
        if is_harmless and checksum < _CHECKSUM_LIMIT and _is_count(ticks):
            return _Bundle(name, parts, mod_parts, checksum, size, ticks)
    raise LaunchError(
        f"The list of mod files the server sent holds an entry that is not allowed: {str(name)[:100]!r}. "
        f"Nothing was loaded. Tell whoever runs the server."
    )


def _missing(runtime: Path, bundle: _Bundle) -> Path | None:
    """Return where ``bundle`` has to be stored, ``None`` when it is here already.

    Raises:
        LaunchError: A link leads from its place in the cache to somewhere else.
    """
    target = _inside(runtime / _CACHE, (f"{bundle.checksum:08X}", *bundle.parts))
    if target is None:
        raise LaunchError(
            f"The place for the mod file {bundle.name} lies outside {runtime / _CACHE}. "
            f"Delete the links in that folder and try again."
        )
    if target.is_file() and target.stat().st_size == bundle.size:
        return None
    own = _inside(runtime.joinpath(*bundle.mod_parts, "bundles"), bundle.parts)
    if own is None or not own.is_file():
        return target
    found = own.stat()
    is_same_time = found.st_mtime_ns // _NANOSECONDS_PER_TICK + _EPOCH_TICKS == bundle.modified_ticks
    is_here = found.st_size == bundle.size and (is_same_time or _checksum_of(own) == bundle.checksum)
    return None if is_here else target


def _inside(folder: Path, parts: tuple[str, ...]) -> Path | None:
    """Return the file ``parts`` names below ``folder``, ``None`` when a link leads out of it."""
    path = folder.joinpath(*parts)
    return path if Path(os.path.realpath(path)).is_relative_to(os.path.realpath(folder)) else None


def _fetch(root: Path, base_url: str, bundle: _Bundle, target: Path, meter: _Meter) -> None:
    """Fetch one file, trying again when it does not arrive whole.

    Raises:
        LaunchError: No attempt worked.
        OSError: The file cannot be stored.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(_PARTIAL_NAME)
    reason = ""
    for _ in range(_ATTEMPTS):
        try:
            partial.unlink(missing_ok=True)
            _receive(base_url, bundle, partial, meter)
            partial.replace(target)
            return
        except LaunchError as error:
            reason = str(error)
            log(root, f"The mod file {bundle.name} was not loaded: {reason}")
        finally:
            partial.unlink(missing_ok=True)
    raise LaunchError(f"The mod file {bundle.name} could not be loaded from the server. {reason}")


def _receive(base_url: str, bundle: _Bundle, partial: Path, meter: _Meter) -> None:
    """Write what the server sends for ``bundle`` into the new file ``partial``.

    Raises:
        LaunchError: The server stopped, or sent something else than announced.
        OSError: The file cannot be written.
    """
    received = checksum = 0
    meter.show(received)
    with closing(sptserver.bundle_content(base_url, bundle.name)) as pieces, partial.open("xb") as file:
        for piece in pieces:
            received += len(piece)
            if received > bundle.size:
                raise LaunchError("The server sent more than it announced.")
            checksum = zlib.crc32(piece, checksum)
            file.write(piece)
            meter.show(received)
        if (received, checksum) != (bundle.size, bundle.checksum):
            raise LaunchError("It arrived incomplete or damaged.")
        # Later launches judge the file by its size alone, so its content has to be on the disk.
        file.flush()
        os.fsync(file.fileno())


def _checksum_of(path: Path) -> int:
    """Return the CRC-32 of a file."""
    checksum = 0
    with path.open("rb") as file:
        while piece := file.read(_STEP):
            checksum = zlib.crc32(piece, checksum)
    return checksum
