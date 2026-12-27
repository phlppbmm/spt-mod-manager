"""Reading the published lists of patches that turn a newer client back into an older one.

Everything read here comes from the internet and is untrusted: it is used only
when every value in it can be true, and refused as a whole otherwise. Nothing
is downloaded here; the caller hands over what it got.
"""

import hashlib
import json
import re
from collections import deque
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal
from urllib.parse import urlsplit

from sptmod.core.errors import InstallationFailedError
from sptmod.core.installation.live_client import CONSISTENCY_FILE_NAME
from sptmod.core.models import Json

MAX_PATCH_BYTES: Final = 100 * 10**9
MAX_LIST_BYTES: Final = 32 * 1024 * 1024

_MAX_BUILD: Final = 10**9
_SHA256: Final = re.compile(r"[0-9a-f]{64}")
_FORBIDDEN_CHARACTERS: Final = frozenset('<>:"|?*')
# Windows gives these names to devices, whatever follows the first dot.
_DEVICE: Final = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³]) *(?:\..*)?", re.IGNORECASE)

type PatchKind = Literal["delta", "new", "del", "bundle"]


@dataclass(frozen=True)
class Patch:
    """One published patch: the builds it leads from and to, and where its document lies."""

    source_build: int
    target_build: int
    document_sha256: str
    document_urls: tuple[str, ...]


@dataclass(frozen=True)
class Download:
    """One file a patch needs, named by its SHA-256; ``chunk_size`` is 0 when no chunk hashes are published."""

    blob: str
    size: int
    chunk_size: int
    chunk_hashes: tuple[str, ...]


@dataclass(frozen=True)
class PatchEntry:
    """One thing a patch does.

    Attributes:
        kind: ``delta`` changes a file, ``new`` brings one, ``del`` removes
            one, ``bundle`` holds many small entries in one zip file.
        path: The file, relative and with ``/``; empty for a bundle.
        blob: The SHA-256 of what is downloaded for it; empty for ``del``.
        size: The size of the blob in bytes.
        chunk_size: The size of the pieces ``chunk_hashes`` belong to, or 0.
        chunk_hashes: The SHA-256 of every piece of the blob.
    """

    kind: PatchKind
    path: str = ""
    blob: str = ""
    size: int = 0
    chunk_size: int = 0
    chunk_hashes: tuple[str, ...] = ()


@dataclass(frozen=True)
class PatchDocument:
    """Everything one patch does to a client of ``source_build``."""

    source_build: int
    target_build: int
    entries: tuple[PatchEntry, ...]

    @property
    def downloads(self) -> tuple[Download, ...]:
        """What has to be downloaded, every blob once."""
        found = {
            entry.blob: Download(entry.blob, entry.size, entry.chunk_size, entry.chunk_hashes)
            for entry in self.entries
            if entry.blob
        }
        return tuple(found.values())

    @property
    def replaced(self) -> tuple[str, ...]:
        """The files of the source client that need not be copied, because the patch removes or brings them.

        ``ConsistencyInfo`` is not among them: the originals are proven with
        the one of the source client. What bundles do is not known here.
        """
        return tuple(
            entry.path
            for entry in self.entries
            if entry.kind in ("del", "new") and entry.path.casefold() != CONSISTENCY_FILE_NAME.casefold()
        )


def parse_manifest(manifest: Mapping[str, Json], schemes: Collection[str] = ("https",)) -> tuple[Patch, ...]:
    """Return the patches the published ``mirrors.json`` offers.

    Patches and mirrors without a document are left out: they offer only the
    single archive of older installers. ``schemes`` are the ones an address
    may have.

    Raises:
        InstallationFailedError: the list is damaged or holds something that
            cannot be true.
    """
    patches: list[Patch] = []
    for item in _list(manifest.get("Patches")):
        entry = _mapping(item)
        mirrors = [_mapping(mirror).get("Document") for mirror in _list(entry.get("Mirrors"))]
        urls = tuple(_url(url, schemes) for url in mirrors if url is not None)
        if entry.get("Document") is not None and urls:
            source, target = _builds(entry)
            patches.append(Patch(source, target, _sha256(entry.get("Document")), urls))
    return tuple(patches)


def find_route(patches: Sequence[Patch], source_build: int, target_build: int) -> tuple[Patch, ...] | None:
    """Return the fewest patches that lead from one build back to the other, in order.

    Empty when both builds are the same, ``None`` when no patches lead there.
    A patch that leads forward in time is never used.
    """
    routes: dict[int, tuple[Patch, ...]] = {source_build: ()}
    waiting = deque([source_build])
    while waiting:
        build = waiting.popleft()
        for patch in patches:
            if patch.source_build == build > patch.target_build and patch.target_build not in routes:
                routes[patch.target_build] = (*routes[build], patch)
                waiting.append(patch.target_build)
    return routes.get(target_build)


def parse_document(raw: bytes, patch: Patch) -> PatchDocument:
    """Return what the downloaded document of ``patch`` describes.

    Raises:
        InstallationFailedError: these are not the bytes the manifest names,
            or they hold something that cannot be true.
    """
    _require(len(raw) <= MAX_LIST_BYTES, "it is too large")
    _require(hashlib.sha256(raw).hexdigest() == patch.document_sha256, "it is not the published one")
    content = _object(raw)
    _require(_builds(content) == (patch.source_build, patch.target_build), "it belongs to other versions of the game")
    entries = tuple(_entry(_mapping(item)) for item in _list(content.get("Entries")))
    paths = [entry.path.casefold() for entry in entries if entry.path]
    _require(len(paths) == len(set(paths)), "it names a file twice")
    document = PatchDocument(patch.source_build, patch.target_build, entries)
    different = {(entry.blob, entry.size, entry.chunk_size, entry.chunk_hashes) for entry in entries if entry.blob}
    _require(len(different) == len(document.downloads), "it contradicts itself about a download")
    _require(sum(download.size for download in document.downloads) <= MAX_PATCH_BYTES, "its downloads are too large")
    return document


def blob_urls(patch: Patch, blob: str) -> tuple[str, ...]:
    """Return where ``blob`` can be downloaded, in the order of the mirrors."""
    return tuple(f"{url.rpartition('/')[0]}/blobs/{blob}" for url in patch.document_urls)


def safe_path(written: str) -> str:
    """Return the relative path ``written`` with ``/`` between its parts.

    Raises:
        InstallationFailedError: it could lead out of a folder, or Windows
            would not take it as the name of an ordinary file.
    """
    path = written.replace("\\", "/")
    # Windows drops dots and spaces at the end of a name, so this refuses every spelling of ".." as well.
    is_safe = path.isprintable() and not _FORBIDDEN_CHARACTERS.intersection(path)
    for part in path.split("/"):
        is_safe = is_safe and part != "" and part[-1] not in " ." and not _DEVICE.fullmatch(part)
    _require(is_safe, f"it names a file that is not allowed: {written!r}")
    return path


def _require(condition: bool, problem: str) -> None:
    """Refuse the list that is being read unless ``condition`` holds."""
    if not condition:
        raise InstallationFailedError(f"The published list of patches cannot be used: {problem}. Try again later.")


def _object(raw: bytes) -> dict[str, Json]:
    """Return the JSON object ``raw`` holds."""
    try:
        content: Json = json.loads(raw)
    except (ValueError, RecursionError):
        content = None
    return _mapping(content)


def _mapping(value: Json) -> dict[str, Json]:
    """Return ``value``, which has to be an object."""
    if not isinstance(value, dict):
        raise _damaged()
    return value


def _list(value: Json) -> list[Json]:
    """Return ``value``, which has to be a list."""
    if not isinstance(value, list):
        raise _damaged()
    return value


def _damaged() -> InstallationFailedError:
    """Return the error for a list without the shape it should have."""
    return InstallationFailedError("The published list of patches is damaged. Try again later.")


def _number(value: Json, limit: int) -> int:
    """Return ``value``, which has to be a whole number from 1 to ``limit``."""
    if not isinstance(value, int) or isinstance(value, bool) or not 0 < value <= limit:
        raise _damaged()
    return value


def _sha256(value: Json) -> str:
    """Return ``value``, which has to be a SHA-256 in lower case."""
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise _damaged()
    return value


def _builds(content: dict[str, Json]) -> tuple[int, int]:
    """Return the builds a patch leads from and to."""
    return (
        _number(content.get("SourceClientVersion"), _MAX_BUILD),
        _number(content.get("TargetClientVersion"), _MAX_BUILD),
    )


def _url(value: Json, schemes: Collection[str]) -> str:
    """Return the address ``value``, which has to be a plain one with one of ``schemes``."""
    is_plain = False
    if isinstance(value, str) and value.isascii() and value.isprintable():
        try:
            parts = urlsplit(value)
            is_plain = parts.scheme in schemes and bool(parts.hostname) and parts.port != 0
        except ValueError:
            pass
        is_plain = is_plain and not set(value) & set(" @?#\\") and "/" in value.partition("://")[2]
    _require(is_plain, f"it names an address that is not allowed: {value!r}")
    return str(value)


def _entry(item: dict[str, Json]) -> PatchEntry:
    """Return the entry of a document that ``item`` describes."""
    match item:
        case {"Kind": "bundle"} if item.get("Path") is None:
            return _download("bundle", "", item)
        case {"Kind": "delta", "Path": str() as path}:
            return _download("delta", safe_path(path), item)
        case {"Kind": "new", "Path": str() as path}:
            return _download("new", safe_path(path), item)
        case {"Kind": "del", "Path": str() as path}:
            return PatchEntry("del", safe_path(path))
        case _:
            raise _damaged()


def _download(kind: PatchKind, path: str, item: dict[str, Json]) -> PatchEntry:
    """Return an entry with a blob, whose chunk hashes have to cover it exactly."""
    blob, size = _sha256(item.get("Blob")), _number(item.get("Size"), MAX_PATCH_BYTES)
    if item.get("ChunkSize") is None and item.get("ChunkHashes") is None:
        return PatchEntry(kind, path, blob, size)
    chunk_size = _number(item.get("ChunkSize"), MAX_PATCH_BYTES)
    hashes = tuple(_sha256(value) for value in _list(item.get("ChunkHashes")))
    _require(len(hashes) == -(-size // chunk_size), "the checks of a download do not cover it")
    return PatchEntry(kind, path, blob, size, chunk_size, hashes)
