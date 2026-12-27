"""Finding the published patches that turn a newer game back, and fetching what they need.

SPT's mirrors name the patches in one list. Each patch has a document, kept in
the cache under its SHA-256, and downloads, which are kept beside the copy.
"""

import hashlib
import os
import tempfile
from collections.abc import Generator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Final

from sptmod.core.errors import (
    ArchiveError,
    ClientBuildMismatchError,
    ForgeUnavailableError,
    InstallationFailedError,
    SptmodError,
)
from sptmod.core.installation.patches import (
    MAX_LIST_BYTES,
    Download,
    Patch,
    PatchDocument,
    blob_urls,
    find_route,
    parse_document,
    parse_manifest,
)
from sptmod.core.models import Progress
from sptmod.core.sptrelease.client import SptReleaseClient, mirror_schemes
from sptmod.core.sptrelease.download import MirrorFile, download_mirror_file
from sptmod.core.workspace import download_cache_dir

PATCH_DOWNLOAD: Final = "patch-download"

_MANIFEST: Final = "mirrors.json"
_DOCUMENTS_DIR_NAME: Final = "patch-documents"
_BEGIN_AGAIN: Final = " If that does not help, create the new installation again in an empty folder."


def published_route(source_build: int, target_build: int) -> tuple[Patch, ...]:
    """Return the patches that lead from one build of the game back to another, in order.

    Raises:
        ClientBuildMismatchError: SPT has published none; the message says
            what the player can do.
        InstallationFailedError: the published list cannot be used.
        SptReleaseUnavailableError: the list cannot be reached.
    """
    patches = _published_patches()
    route = find_route(patches, source_build, target_build)
    if route is not None:
        return route
    if any(patch.source_build > source_build for patch in patches):
        raise ClientBuildMismatchError(
            "SPT can only turn back a newer version of the game. "
            "Update the game first with its launcher or Steam, then try again."
        )
    raise ClientBuildMismatchError(
        "SPT has not published the patch for your version of the game yet. "
        "That usually takes less than a day after an update of the game: try again later."
    )


def is_withdrawn(route: Sequence[Patch], folder: Path) -> bool:
    """Return whether SPT no longer offers ``route`` and not everything it needs is in ``folder``.

    While that cannot be found out, it counts as offered.
    """
    with suppress(SptmodError):
        if not missing_size(read_documents(route, folder), folder):
            return False
    with suppress(SptmodError):
        offered = {(patch.source_build, patch.target_build, patch.document_sha256) for patch in _published_patches()}
        return any((patch.source_build, patch.target_build, patch.document_sha256) not in offered for patch in route)
    return False


def read_documents(route: Sequence[Patch], kept: Path | None = None) -> tuple[PatchDocument, ...]:
    """Return what every patch of ``route`` does, downloading only what is neither in ``kept`` nor in the cache.

    Raises:
        InstallationFailedError: a document cannot be used.
        ArchiveError: the servers have another document than SPT published.
        ForgeUnavailableError: no server could be reached.
    """
    return tuple(parse_document(_document(patch, kept), patch) for patch in route)


def keep_documents(route: Sequence[Patch], folder: Path) -> None:
    """Make sure that ``folder`` holds the documents of ``route``.

    Raises:
        OSError: the disk refuses it.
    """
    for patch in route:
        folder.mkdir(exist_ok=True)
        if _published(folder, patch) is None:
            (folder / patch.document_sha256).write_bytes(_document(patch, None))


def missing_size(documents: Sequence[PatchDocument], folder: Path | None) -> int:
    """Return how many bytes of the downloads of ``documents`` are not in ``folder`` yet."""
    missing = 0
    for download in _downloads(documents):
        names = (download.blob, f"{download.blob}.{download.blob}.part")
        begun = [folder / name for name in names] if folder is not None else []
        have = max((place.stat().st_size for place in begun if place.is_file()), default=0)
        missing += max(download.size - have, 0)
    return missing


def download_patches(
    route: Sequence[Patch], documents: Sequence[PatchDocument], folder: Path, progress: Progress
) -> None:
    """Put every download of the patches into ``folder``, named by its SHA-256 and proven by it.

    One that is there already is only proven. ``progress`` is told about all
    of them together and never less than before; what it raises stops this.

    Raises:
        ArchiveError: the servers have another file than SPT published.
        ForgeUnavailableError: no server could be reached.
    """
    wanted: dict[str, tuple[Patch, Download]] = {}
    for patch, document in zip(route, documents, strict=True):
        for download in document.downloads:
            wanted.setdefault(download.blob, (patch, download))
    total = sum(download.size for _, download in wanted.values())
    done = reached = 0
    for patch, download in wanted.values():

        def report(step: str, percent: int, message: str, size: int = download.size, before: int = done) -> None:
            nonlocal reached
            del step, message
            # The check of a file counts from zero again.
            reached = max(reached, before + size * min(percent, 100) // 100)
            progress(
                step=PATCH_DOWNLOAD,
                percent=reached * 100 // total,
                message=f"Downloading the patches: {reached / 1e9:.1f} of {total / 1e9:.1f} GB",
            )

        file = MirrorFile(
            blob_urls(patch, download.blob),
            download.blob,
            download.size,
            download.chunk_size or None,
            download.chunk_hashes,
        )
        with _named("patch that turns the game back", _BEGIN_AGAIN):
            download_mirror_file(file, folder / download.blob, report)
        done += download.size


def drop_downloads(route: Sequence[Patch], remaining: Sequence[PatchDocument], folder: Path) -> None:
    """Remove from ``folder`` every file but the documents of ``route`` and what ``remaining`` still needs."""
    needed = {patch.document_sha256 for patch in route}
    for download in _downloads(remaining):
        needed |= {download.blob, f"{download.blob}.{download.blob}.part"}
    for file in folder.iterdir():
        if file.is_file() and file.name not in needed:
            file.unlink()


def _published_patches() -> tuple[Patch, ...]:
    """Return every patch SPT offers now."""
    with SptReleaseClient() as client:
        return parse_manifest(client.manifest(_MANIFEST), mirror_schemes())


def _downloads(documents: Sequence[PatchDocument]) -> tuple[Download, ...]:
    """Return what the patches need, a file several of them share once."""
    return tuple({download.blob: download for document in documents for download in document.downloads}.values())


def _document(patch: Patch, kept: Path | None) -> bytes:
    """Return the published document of ``patch``."""
    cache = download_cache_dir().with_name(_DOCUMENTS_DIR_NAME)
    found = (None if kept is None else _published(kept, patch)) or _published(cache, patch)
    if found is not None:
        return found
    cache.mkdir(exist_ok=True)
    # A folder of its own, because several games can be planned at the same time.
    with tempfile.TemporaryDirectory(dir=cache) as folder:
        place = Path(folder, patch.document_sha256)

        def stop_when_too_large(step: str, percent: int, message: str) -> None:
            del step, percent, message
            if sum(file.stat().st_size for file in place.parent.iterdir()) > MAX_LIST_BYTES:
                raise InstallationFailedError("The description of the patch is far too large. Try again later.")

        with _named("description of the patch that turns the game back"):
            download_mirror_file(MirrorFile(patch.document_urls, patch.document_sha256), place, stop_when_too_large)
        raw = place.read_bytes()
        os.replace(place, cache / place.name)
    return raw


def _published(folder: Path, patch: Patch) -> bytes | None:
    """Return the document of ``patch`` in ``folder``, ``None`` when it is not there as it was published."""
    with suppress(OSError):
        raw = (folder / patch.document_sha256).read_bytes()
        if hashlib.sha256(raw).hexdigest() == patch.document_sha256:
            return raw
    return None


@contextmanager
def _named(what: str, advice: str = "") -> Generator[None]:
    """Say in words of the player what could not be downloaded."""
    try:
        yield
    except ArchiveError as error:
        raise ArchiveError(
            f"The download of the {what} is not the one SPT published, so it was not used. Try again later."
        ) from error
    except ForgeUnavailableError as error:
        raise ForgeUnavailableError(
            f"The {what} cannot be downloaded right now: SPT's servers cannot be reached, or they no longer have it. "
            f"Check your internet connection and try again later.{advice}"
        ) from error
