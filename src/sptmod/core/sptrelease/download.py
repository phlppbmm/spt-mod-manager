"""Downloading a release archive and checking that it is the one SPT published."""

import hashlib
from functools import partial
from pathlib import Path
from typing import Final

from sptmod.core.errors import ArchiveError, ForgeUnavailableError
from sptmod.core.forge import cache
from sptmod.core.forge.client import ForgeClient
from sptmod.core.forge.download import download_cached
from sptmod.core.models import Progress
from sptmod.core.sptrelease.client import SptMirror, SptRelease

CHECK_STEP: Final = "check"
CHECK_MESSAGE: Final = "checking the download"

_SHA256_HEX_LENGTH: Final = 64
_CHECK_CHUNK: Final = 4 * 1024 * 1024


class _Stopped(BaseException):
    """Carries what a progress callback raised past everything that handles a failed download."""

    def __init__(self, reason: BaseException) -> None:
        """Remember ``reason``."""
        super().__init__()
        self.reason = reason


class _WrongFileError(ArchiveError):
    """The archive does not have the published checksum."""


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
    reporter = None if progress is None else partial(_report, progress)
    try:
        with ForgeClient() as client:
            if release.mirrors:
                return _download_checked(client, release, reporter)
            return download_cached(
                client,
                release.download_url,
                f"spt-{release.version}",
                progress=reporter,
                expected_length=release.content_length,
            )
    except _Stopped as stopped:
        raise stopped.reason from stopped.reason.__cause__


def _report(progress: Progress, step: str, percent: int, message: str) -> None:
    """Call ``progress`` and keep what it raises apart from the errors of the download."""
    try:
        progress(step, percent, message)
    except BaseException as reason:
        raise _Stopped(reason) from reason


def _download_checked(client: ForgeClient, release: SptRelease, progress: Progress | None) -> Path:
    """Fetch the archive from the first address that has the one with the published checksum.

    An address whose archive is kept already goes first. A kept part may stem
    from a wrong file. When the result does not fit, the same address is
    therefore asked once more, for the whole file.
    """
    unreachable: ForgeUnavailableError | None = None
    mismatch = False
    for mirror in sorted(release.mirrors, key=lambda mirror: cache.find(_checked_key(release, mirror)) is None):
        key = _checked_key(release, mirror)
        for _attempt in range(2):
            continued = cache.holds_part(key)
            try:
                return download_cached(
                    client, mirror.url, key, progress=progress, check=partial(_check, mirror.checksum, progress)
                )
            except ForgeUnavailableError as error:
                unreachable = error
                break
            except _WrongFileError:
                mismatch = True
                if not continued:
                    break
    if mismatch:
        raise ArchiveError(
            f"The download of SPT {release.version} is not the file SPT published, so it was not used. "
            "Nothing was changed. Try again later."
        )
    raise ForgeUnavailableError(
        f"SPT {release.version} cannot be downloaded right now, because no server that has it could be reached. "
        "Nothing was changed. Try again later."
    ) from unreachable


def _checked_key(release: SptRelease, mirror: SptMirror) -> str:
    """Return the cache key of the archive ``mirror`` has, different for every upload."""
    return f"spt-{release.version}-{mirror.checksum}"


def _check(checksum: str, progress: Progress | None, archive: Path) -> None:
    """Compare ``archive`` with ``checksum``, a SHA-256 or an MD5 in hex.

    Raises:
        _WrongFileError: it is another file.
    """
    digest = hashlib.sha256() if len(checksum) == _SHA256_HEX_LENGTH else hashlib.md5(usedforsecurity=False)
    size, done = archive.stat().st_size, 0
    with archive.open("rb") as file:
        while chunk := file.read(_CHECK_CHUNK):
            digest.update(chunk)
            done += len(chunk)
            if progress is not None:
                progress(CHECK_STEP, done * 100 // size, CHECK_MESSAGE)
    if digest.hexdigest() != checksum:
        raise _WrongFileError(f"{archive.name} has another checksum than published")
