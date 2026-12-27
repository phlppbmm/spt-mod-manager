"""Downloading files from SPT's mirrors and checking that they are the ones SPT published."""

import hashlib
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Final

from sptmod.core.errors import ArchiveError, ForgeUnavailableError
from sptmod.core.forge import cache
from sptmod.core.forge.client import ForgeClient
from sptmod.core.forge.download import (
    CACHE_HIT_MESSAGE,
    DOWNLOAD_STEP,
    download_cached,
    fetch_rest,
    range_total,
)
from sptmod.core.models import Progress
from sptmod.core.sptrelease.client import SptRelease

CHECK_STEP: Final = "check"
CHECK_MESSAGE: Final = "checking the download"

_SHA256_HEX_LENGTH: Final = 64
_CHECK_BLOCK: Final = 4 * 1024 * 1024
_REPAIR_ROUNDS: Final = 3
_PARTIAL_CONTENT: Final = 206
_OK: Final = 200


@dataclass(frozen=True)
class MirrorFile:
    """A file on SPT's mirrors and what its content is checked against.

    Attributes:
        addresses: Where the file lies, best first.
        checksum: The SHA-256 or MD5 of the whole file in hex.
        size: The size in bytes, None when it is unknown.
        chunk_size: The size of the pieces ``chunk_checksums`` are for.
        chunk_checksums: The SHA-256 of every piece in hex; the last piece may
            be shorter. They let a damaged piece be fetched again alone, and
            are ignored unless their number fits the sizes.
    """

    addresses: tuple[str, ...]
    checksum: str
    size: int | None = None
    chunk_size: int | None = None
    chunk_checksums: tuple[str, ...] = ()

    @property
    def chunks(self) -> tuple[range, ...]:
        """The bytes of every piece that can be repaired alone, none without usable checksums."""
        if not self.size or not self.chunk_size:
            return ()
        starts = range(0, self.size, self.chunk_size)
        if len(starts) != len(self.chunk_checksums):
            return ()
        return tuple(range(start, min(start + self.chunk_size, self.size)) for start in starts)


class _Stopped(BaseException):
    """Carries what a progress callback raised past everything that handles a failed download."""

    def __init__(self, reason: BaseException) -> None:
        """Remember ``reason``."""
        super().__init__()
        self.reason = reason


class _WrongFileError(ArchiveError):
    """No address had the file with the published checksum, but one had another file."""


def download_release(release: SptRelease, progress: Progress | None = None) -> Path:
    """Return the checked archive of ``release``, downloading what is still missing of it.

    The addresses are tried in order: one that is unreachable or has another
    file than SPT published leads to the next. An archive downloaded earlier is
    checked in the same way, and an interrupted download is continued. Only an
    archive SPT publishes no checksum for is checked by its size alone.

    Whatever ``progress`` raises stops the download and is passed on unchanged.
    What arrived until then is kept, so the next call continues it, or only
    checks it when all of it had arrived.

    Args:
        release: A release with a download.
        progress: Optional callback for the progress of the download and of
            the check after it.

    Returns:
        The path of the archive in the download cache; its folder is named
        after its key there.

    Raises:
        ArchiveError: a server had another file than SPT published, and none
            had the right one.
        ForgeUnavailableError: no server that has the archive could be reached.
    """
    with _passing_on_stops(), ForgeClient() as client:
        if release.mirrors:
            with _explaining(f"SPT {release.version}", " Nothing was changed."):
                return _cached_release(client, release, _reporter(progress))
        return download_cached(
            client,
            release.download_url,
            f"spt-{release.version}",
            progress=_reporter(progress),
            expected_length=release.content_length,
        )


def download_mirror_file(file: MirrorFile, target: Path, progress: Progress | None = None) -> None:
    """Put ``file`` at ``target`` once its content is checked.

    A file that is there already and has the checksum is left alone. Otherwise
    the addresses are tried in order, as for :func:`download_release`. When the
    file comes with checksums of its chunks, only damaged ones are fetched
    again, a few times from one address and then from the next.

    Whatever ``progress`` raises stops the download and is passed on unchanged.
    What arrived is kept beside ``target`` as ``<name>.<checksum>.part``, and
    the next call goes on with it. Two calls must not work on the same target
    at the same time.

    Args:
        file: The file to fetch.
        target: Where it belongs; missing folders are created.
        progress: Optional callback for the progress of the download and of
            the check after it.

    Raises:
        ArchiveError: a server had another file than SPT published, and none
            had the right one.
        ForgeUnavailableError: no server that has the file could be reached.
    """
    reporter = _reporter(progress)
    with _passing_on_stops():
        if target.is_file() and _damage(target, file, reporter) is None:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        work = target.with_name(f"{target.name}.{file.checksum.lower()}.part")
        with ForgeClient() as client, _explaining(target.name, ""):
            _fill(client, file, work, reporter)
        work.replace(target)


def _reporter(progress: Progress | None) -> Progress | None:
    """Return ``progress`` with what it raises kept apart from the errors of the download."""
    return None if progress is None else partial(_report, progress)


def _report(progress: Progress, step: str, percent: int, message: str) -> None:
    """Call ``progress`` and wrap what it raises."""
    try:
        progress(step, percent, message)
    except BaseException as reason:
        raise _Stopped(reason) from reason


@contextmanager
def _passing_on_stops() -> Generator[None]:
    """Raise what the progress callback raised, as it was."""
    try:
        yield
    except _Stopped as stopped:
        raise stopped.reason from stopped.reason.__cause__


@contextmanager
def _explaining(name: str, consequence: str) -> Generator[None]:
    """Say in plain words that the download called ``name`` failed."""
    try:
        yield
    except _WrongFileError as error:
        raise ArchiveError(
            f"The download of {name} is not the file SPT published, so it was not used.{consequence} Try again later."
        ) from error
    except ForgeUnavailableError as error:
        raise ForgeUnavailableError(
            f"{name} cannot be downloaded right now, because no server that has it could be reached."
            f"{consequence} Try again later."
        ) from error


def _cached_release(client: ForgeClient, release: SptRelease, progress: Progress | None) -> Path:
    """Return the archive of ``release`` from the download cache, fetching it when it is not there.

    Every upload has a key of its own, so different ones never share a file.
    The one that is kept already goes first.

    Raises:
        _WrongFileError: a server had another file, and none the right one.
        ForgeUnavailableError: no server could be reached.
    """
    uploads: dict[str, list[str]] = {}
    for mirror in release.mirrors:
        uploads.setdefault(f"spt-{release.version}-{mirror.checksum}", []).append(mirror.url)
    name = PurePosixPath(release.archive_name.replace("\\", "/")).name
    failures: list[ArchiveError | ForgeUnavailableError] = []
    for key in sorted(uploads, key=lambda key: cache.find(key) is None):
        file = MirrorFile(tuple(uploads[key]), key.rpartition("-")[2])
        try:
            return _cached_file(client, file, key, name, progress)
        except (_WrongFileError, ForgeUnavailableError) as error:
            failures.append(error)
    raise next((error for error in failures if isinstance(error, _WrongFileError)), failures[-1])


def _cached_file(client: ForgeClient, file: MirrorFile, key: str, name: str, progress: Progress | None) -> Path:
    """Return ``file`` from the download cache, where it joins under ``key`` only once it is checked."""
    cached = cache.find(key)
    if cached is not None:
        if _damage(cached, file, progress) is None:
            if progress is not None:
                progress(DOWNLOAD_STEP, 100, CACHE_HIT_MESSAGE)
            return cached
        cache.remove(key)
    state = cache.claim(key, None, file.addresses[0])
    try:
        _fill(client, file, state.work, progress)
        archive = cache.keep(state, name, key)
    except BaseException:
        cache.release(state, key)
        raise
    cache.sweep(key)
    return archive


def _fill(client: ForgeClient, file: MirrorFile, work: Path, progress: Progress | None) -> None:
    """Complete ``work`` until it has the content of ``file``, asking one address after the other.

    Raises:
        _WrongFileError: an address had another file, and none the right one.
        ForgeUnavailableError: no address could be reached.
    """
    if file.size is None and _length(work) and _damage(work, file, progress) is None:
        return
    wrong = False
    unreachable: ForgeUnavailableError | None = None
    for address in file.addresses:
        try:
            if _fill_from(client, address, file, work, progress):
                return
            wrong = True
        except ForgeUnavailableError as error:
            unreachable = error
    if wrong:
        raise _WrongFileError(f"{work.name} has another checksum than published")
    raise ForgeUnavailableError("no address could be reached") from unreachable


def _fill_from(
    client: ForgeClient, address: str, file: MirrorFile, work: Path, progress: Progress | None
) -> bool:
    """Complete ``work`` from ``address`` and return whether it has the right content then.

    Damaged chunks are fetched again and stay in place for the next address
    when that does not help. A file that is wrong as a whole is removed; when
    a part from before went into it, that may be the reason, and the address
    is asked once more for all of it.
    """
    continued = _length(work) > 0
    _fetch(client, address, file, work, progress)
    for _round in range(_REPAIR_ROUNDS):
        damage = _damage(work, file, progress)
        if damage is None:
            return True
        if damage:
            _repair(client, address, file, work, damage, progress)
            continue
        work.unlink()
        if not continued:
            return False
        continued = False
        _fetch(client, address, file, work, progress)
    return _damage(work, file, progress) is None


def _fetch(client: ForgeClient, address: str, file: MirrorFile, work: Path, progress: Progress | None) -> None:
    """Fetch what ``work`` lacks to its full length, and cut off what is too much."""
    offset = _length(work)
    if file.size is None or offset < file.size:
        state = cache.PartState(work=work, offset=offset, name=None, expected_length=file.size, url=address)
        fetch_rest(client, address, state, progress, file.size)
    if file.size is not None and _length(work) > file.size:
        with work.open("r+b") as sink:
            sink.truncate(file.size)


def _damage(path: Path, file: MirrorFile, progress: Progress | None) -> list[range] | None:
    """Compare ``path`` with the published checksums.

    Returns:
        None when it is the right file, otherwise the pieces that can be
        fetched again alone; none of them when it is wrong as a whole.
    """
    whole = hashlib.sha256() if len(file.checksum) == _SHA256_HEX_LENGTH else hashlib.md5(usedforsecurity=False)
    pieces = [hashlib.sha256() for _ in file.chunks]
    length, done = _length(path), 0
    # Without chunks the file is one piece, whose checksum nobody asks for.
    piece_size = file.chunk_size if pieces and file.chunk_size else max(length, 1)
    with path.open("rb") as source:
        while block := source.read(min(_CHECK_BLOCK, piece_size - done % piece_size)):
            whole.update(block)
            for piece in pieces[done // piece_size :][:1]:
                piece.update(block)
            done += len(block)
            if progress is not None:
                progress(CHECK_STEP, done * 100 // length, CHECK_MESSAGE)
    if whole.hexdigest() == file.checksum.lower():
        return None
    return [
        chunk
        for chunk, piece, checksum in zip(file.chunks, pieces, file.chunk_checksums, strict=bool(pieces))
        if piece.hexdigest() != checksum.lower()
    ]


def _repair(
    client: ForgeClient,
    address: str,
    file: MirrorFile,
    work: Path,
    damage: Sequence[range],
    progress: Progress | None,
) -> None:
    """Fetch the pieces ``damage`` from ``address`` into ``work``.

    A server that sends the whole file instead has repaired everything with
    one answer. One that sends anything else is not asked for more.
    """
    message = f"fetching {len(damage)} damaged parts again"
    with work.open("r+b") as sink:
        for number, piece in enumerate(damage):
            with client.stream(address, headers={"Range": f"bytes={piece.start}-{piece.stop - 1}"}) as response:
                whole = response.status_code == _OK
                fits = response.status_code == _PARTIAL_CONTENT and (
                    range_total(response.headers.get("Content-Range"), piece.start) == file.size
                )
                if not whole and not fits:
                    return
                sink.seek(0 if whole else piece.start)
                left = file.size or 0 if whole else len(piece)
                for block in response.chunks:
                    left -= sink.write(block[:left])
                    if progress is not None:
                        progress(DOWNLOAD_STEP, number * 100 // len(damage), message)
                    if not left:
                        break
                if whole:
                    return


def _length(path: Path) -> int:
    """Return the size of ``path``, 0 when it does not exist."""
    return path.stat().st_size if path.exists() else 0
