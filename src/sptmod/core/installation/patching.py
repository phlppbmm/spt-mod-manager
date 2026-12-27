"""Turning a copy of a newer client back into an older one, one published patch at a time.

The copy can be thrown away, the player's own game is never touched. Every
result is proven against the ``ConsistencyInfo`` of the older client before it
replaces anything, so a file is always either the original or a proven result,
and a call that was cut off at any point can be repeated.

The proof is as strong as that list: up to 0.16.x an MD5, later only the sum of
all bytes. An original and its result can have the same size and the same sum.
Then the list cannot tell whether the file was changed already, so the SHA-256
of such a result is noted down before it moves into place.
"""

import gzip
import hashlib
import os
import stat
import tempfile
import time
import zlib
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Final, Literal
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

from sptmod.core import durable
from sptmod.core.errors import InstallationFailedError, LiveClientError
from sptmod.core.hdiff import PatchError, apply_patch, read_patch
from sptmod.core.installation.copying import plain_reason
from sptmod.core.installation.live_client import (
    CONSISTENCY_FILE_NAME,
    Consistency,
    ConsistencyEntry,
    is_needed,
    read_consistency,
)
from sptmod.core.installation.patches import MAX_PATCH_BYTES, PatchDocument, safe_path
from sptmod.core.models import Progress

PATCH: Final = "patch"

_WORK_DIR_NAME: Final = "patching"
_RESULT_NAME: Final = "result"
_DELTA_NAME: Final = "delta"
_CONSISTENCY_KEY: Final = CONSISTENCY_FILE_NAME.casefold()
_MAX_CONSISTENCY_BYTES: Final = 32 * 1024 * 1024
# A delta that is larger than what it makes helps nobody; the slack is for tiny files.
_DELTA_SLACK_BYTES: Final = 1024 * 1024
_CHUNK_BYTES: Final = 1024 * 1024
_REPORT_SECONDS: Final = 1.0
_UNREADABLE: Final = (BadZipFile, gzip.BadGzipFile, zlib.error, EOFError, RuntimeError, ValueError, PatchError)
_CHECK_THE_GAME: Final = (
    "Let the launcher or Steam check the game files, then create the new installation again in an empty folder."
)

type _Check = Callable[[], None]
type _Blobs = Callable[[str], Path]


def apply_step(
    client: Path,
    document: PatchDocument,
    blobs: _Blobs,
    work: Path,
    progress: Progress | None,
    check: _Check,
) -> None:
    """Turn ``client`` from the source client of one patch into its target client.

    Does nothing when it is the complete target client already. After an
    interruption the same call with the same ``work`` goes on.

    Args:
        client: The copy to change. Files :attr:`PatchDocument.replaced`
            names may be missing in it, everything else has to be there.
        document: What the patch does.
        blobs: Returns the downloaded file for a SHA-256, which it has proven.
        work: A folder of ours on the disk of ``client``; what is kept there
            is needed to go on after an interruption.
        progress: Told about the bytes that were checked and made.
        check: Called for every file and every piece of one; stops by raising.
            While a delta is applied to one file it is not called.

    Raises:
        InstallationFailedError: the game is damaged or was modified, the patch
            is damaged or cannot be proven, or the disk refuses something.
    """
    try:
        folder = work / _WORK_DIR_NAME
        folder.mkdir(parents=True, exist_ok=True)
        notes = folder / f"made-{document.source_build}-{document.target_build}"
        _tidy(folder, notes)
        _Step(_Client(client, check), document, _Work(folder, notes, blobs), check).run(progress)
        _tidy(folder)
        folder.rmdir()
    except LiveClientError as error:
        raise InstallationFailedError(str(error)) from error
    except OSError as error:
        raise InstallationFailedError(
            f"The game could not be turned back to the older version: {plain_reason(error)}. "
            f"You can continue it by choosing the same folder again."
        ) from error


def space_to_patch(
    client: Path, documents: Sequence[PatchDocument], blobs: _Blobs, *, is_shared: bool, copied_at: int
) -> int:
    """Return how many bytes applying ``documents`` to ``client`` one after the other takes at most.

    What a patch brings and removes is known only once it is downloaded.

    Args:
        client: The copy, some files of which may be changed already.
        documents: The patches still to apply.
        blobs: As for :func:`apply_step`.
        is_shared: The files of the copy share their data with the game, so
            replacing one frees nothing.
        copied_at: The time in nanoseconds after which a file of the copy was
            not copied but made, and shares nothing.

    Raises:
        InstallationFailedError: a patch is damaged or cannot be proven.
        OSError: the disk refuses something.
    """

    def check() -> None:
        """Go on: this takes a moment only."""

    copy = _Client(client, check)
    sizes: dict[str, int] = {}
    for document in documents:
        with tempfile.TemporaryDirectory() as folder:
            step = _Step(copy, document, _Work(Path(folder), Path(folder, "none"), blobs), check)
            for path, size in step.results().items():
                sizes[path] = max(size, sizes.get(path, 0))
    return sum(max(size - copy.freed(path, is_shared, copied_at), 0) for path, size in sizes.items()) + max(
        sizes.values(), default=0
    )


@dataclass(frozen=True)
class _Change:
    """One file a patch makes: from a blob, or from a member of a blob that is a bundle."""

    kind: Literal["delta", "new"]
    path: str
    blob: str
    member: ZipInfo | None = None


@dataclass(frozen=True)
class _Work:
    """The folder of one step, the notes in it that outlive an interruption, and the downloads."""

    folder: Path
    notes: Path
    blobs: _Blobs

    def note(self, path: str, file: Path) -> None:
        """Write down that ``file`` is the finished result for ``path``, so that it survives a power cut."""
        with self.notes.open("a", encoding="utf-8") as stream:
            # A line that was cut off must not spoil this one.
            stream.write(f"\n{_line(path, file)}\n")
            stream.flush()
            os.fsync(stream.fileno())

    def is_noted(self, path: str, file: Path) -> bool:
        """Return whether ``file`` was written down as the finished result for ``path``."""
        if not self.notes.exists():
            return False
        return _line(path, file) in self.notes.read_text(encoding="utf-8", errors="replace").split("\n")


class _Client:
    """The files of the copy, found whatever the casing of their paths."""

    def __init__(self, root: Path, check: _Check) -> None:
        self._places = {"": root}
        self._refuse_link(root)
        waiting = [root]
        while waiting:
            check()
            for place in sorted(waiting.pop().iterdir()):
                self._refuse_link(place)
                key = place.relative_to(root).as_posix().casefold()
                if key in self._places:
                    raise InstallationFailedError(
                        f"The copy of the game holds {place} twice, in different casing. {_CHECK_THE_GAME}"
                    )
                self._places[key] = place
                if place.is_dir():
                    waiting.append(place)

    @property
    def root(self) -> Path:
        """The folder of the copy."""
        return self._places[""]

    def place(self, path: str) -> Path:
        """Return where ``path`` lies or belongs, in the casing of what is there."""
        key = path.casefold()
        if key not in self._places:
            above, _, name = path.rpartition("/")
            self._places[key] = self.place(above) / name
        return self._places[key]

    def size(self, path: str) -> int | None:
        """Return the size of a file, ``None`` when there is none."""
        place = self.place(path)
        return place.stat().st_size if place.is_file() else None

    def freed(self, path: str, is_shared: bool, copied_at: int) -> int:
        """Return how many bytes replacing a file frees; see :func:`space_to_patch`."""
        place = self.place(path)
        if not place.is_file() or (is_shared and place.stat().st_mtime_ns <= copied_at):
            return 0
        return place.stat().st_size

    def put(self, made: Path, path: str) -> None:
        """Move a finished file to its place, replacing what is there."""
        place = self.place(path)
        place.parent.mkdir(parents=True, exist_ok=True)
        os.replace(made, place)

    @staticmethod
    def _refuse_link(place: Path) -> None:
        """Make sure ``place`` is an ordinary file or folder, so nothing outside the copy is changed."""
        if place.is_symlink() or place.is_junction() or not (place.is_dir() or place.is_file()):
            raise InstallationFailedError(
                f"The copy of the game cannot be changed: {place} is a link to another place or no ordinary file."
            )


@dataclass
class _Report:
    """Tells the player how much is done, once per percent or per second."""

    progress: Progress | None
    total: int
    _title: str = ""
    _size: int = 0
    _part: int = 0
    _before: int = 0
    _told: tuple[int, float] = (-1, 0.0)

    def begin(self, title: str, size: int) -> None:
        """Start a part of the work that handles ``size`` bytes."""
        self._before += self._part
        self._title, self._size, self._part, self._told = title, size, 0, (-1, 0.0)
        self.advance(0)

    def advance(self, count: int) -> None:
        """Count ``count`` more bytes as handled."""
        self._part += count
        percent = min((self._before + self._part) * 100 // max(self.total, 1), 100)
        now = time.monotonic()
        if self.progress is None or (percent == self._told[0] and now - self._told[1] < _REPORT_SECONDS):
            return
        self._told = percent, now
        self.progress(
            step=PATCH,
            percent=percent,
            message=f"{self._title}: {self._part / 1e9:.1f} of {self._size / 1e9:.1f} GB",
        )


@dataclass
class _Step:
    """One patch being applied to one copy."""

    client: _Client
    document: PatchDocument
    work: _Work
    check: _Check
    _changes: dict[str, _Change] = field(default_factory=dict[str, _Change])
    _removed: dict[str, str] = field(default_factory=dict[str, str])

    def run(self, progress: Progress | None) -> None:
        """Do everything that is not done yet; see :func:`apply_step`."""
        current = read_consistency(self.client.root)
        if current is not None and current.build == self.document.target_build:
            self._require_complete(current.entries)
            return
        if current is None or current.build != self.document.source_build:
            raise InstallationFailedError(
                f"The copy of the game cannot be checked: its {CONSISTENCY_FILE_NAME} is missing, damaged or "
                f"of another version. {_CHECK_THE_GAME}"
            )
        wanted = self._read()
        self._require_complete([entry for key, entry in wanted.items() if key not in self._changes])

        to_check = sum(self.client.size(change.path) or 0 for change in self._changes.values())
        to_make = sum(wanted[key].size for key in self._changes)
        report = _Report(progress, to_check + to_make)
        report.begin("Checking the game", to_check)
        originals = _by_key(current.entries)
        done = self._prove_originals(originals, wanted, report)
        report.begin("Turning the game back", to_make)
        for key, change in self._changes.items():
            if key not in done:
                self._make(change, originals.get(key), wanted[key])
            report.advance(wanted[key].size)
        for path in self._removed.values():
            self.check()
            self.client.place(path).unlink(missing_ok=True)
        self._require_complete(wanted.values())
        self.check()
        durable.flush(self.client.root)
        self.client.put(self.work.folder / CONSISTENCY_FILE_NAME, CONSISTENCY_FILE_NAME)

    def results(self) -> dict[str, int]:
        """Return the size of every file the patch makes, by its path without casing."""
        wanted = self._read()
        return {key: wanted[key].size for key in self._changes}

    def _read(self) -> dict[str, ConsistencyEntry]:
        """Read the patch and return the files of the target client, which have to prove everything it makes."""
        self._collect()
        wanted = _by_key(self._read_target().entries)
        for key, change in self._changes.items():
            if key not in wanted or not _is_provable(wanted[key]):
                raise InstallationFailedError(
                    f"The patch cannot be used: its result for {change.path} cannot be checked."
                )
        return wanted

    def _collect(self) -> None:
        """Collect what the patch does from the document and its bundles."""
        unpacked = 0
        for entry in self.document.entries:
            if entry.kind == "bundle":
                self.check()
                with _explained("a part of it"), ZipFile(self.work.blobs(entry.blob)) as bundle:
                    members = bundle.infolist()
                for member in members:
                    unpacked += member.file_size
                    self._add_member(entry.blob, member)
            elif entry.kind == "del":
                self._add(entry.path, None)
            else:
                self._add(entry.path, _Change(entry.kind, entry.path, entry.blob))
        if unpacked > MAX_PATCH_BYTES:
            raise InstallationFailedError("The patch cannot be used: what it holds is too large.")

    def _add_member(self, blob: str, member: ZipInfo) -> None:
        """Take in one member of a bundle."""
        # orig_filename still holds what zipfile cuts off or replaces in the name.
        written, _, kind = member.orig_filename.rpartition(".")
        if stat.S_ISLNK(member.external_attr >> 16) or member.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
            raise InstallationFailedError(f"The patch cannot be used: {written!r} in it is not allowed.")
        path = safe_path(written)
        match kind:
            case "del":
                self._add(path, None)
            case "delta" | "new":
                self._add(path, _Change(kind, path, blob, member))
            case _:
                raise InstallationFailedError(f"The patch cannot be used: it holds something unknown for {path}.")

    def _add(self, path: str, change: _Change | None) -> None:
        """Take in what happens to ``path``, ``None`` when it is removed."""
        key = path.casefold()
        if key in self._changes or key in self._removed:
            raise InstallationFailedError(f"The patch cannot be used: it names {path} twice.")
        if change is None:
            self._removed[key] = path
        else:
            self._changes[key] = change

    def _read_target(self) -> Consistency:
        """Take the list of the target client out of the patch and read it."""
        change = self._changes.pop(_CONSISTENCY_KEY, None)
        if change is None or change.kind != "new":
            raise InstallationFailedError("The patch cannot be used: it does not say how to check its result.")
        self._save(change, self.work.folder / CONSISTENCY_FILE_NAME, _MAX_CONSISTENCY_BYTES)
        target = read_consistency(self.work.folder)
        if target is None or target.build != self.document.target_build:
            raise InstallationFailedError("The patch cannot be used: the list to check its result with is damaged.")
        return target

    def _require_complete(self, entries: Iterable[ConsistencyEntry]) -> None:
        """Make sure that listed files are there with their size.

        One the game can do without may have been missing from the start, as
        long as the patch has nothing to do with it.
        """
        for entry in entries:
            key = entry.path.casefold()
            is_strict = is_needed(entry) or key in self._changes or key in self._removed
            if is_strict and self.client.size(entry.path) != entry.size:
                raise InstallationFailedError(
                    f"The copy of the game is not complete: {entry.path!r} is missing or has the wrong size. "
                    f"{_CHECK_THE_GAME}"
                )

    def _prove_originals(
        self, current: Mapping[str, ConsistencyEntry], wanted: Mapping[str, ConsistencyEntry], report: _Report
    ) -> set[str]:
        """Return the files that are right already, after making sure every other delta has its true original."""
        done: set[str] = set()
        for key, change in self._changes.items():
            self.check()
            size = self.client.size(change.path)
            if self._is_done(change, current.get(key), wanted[key]):
                done.add(key)
            report.advance(size or 0)
        return done

    def _is_done(self, change: _Change, original: ConsistencyEntry | None, result: ConsistencyEntry) -> bool:
        """Return whether the file is the result already, refusing a delta without its true original."""
        path, place = change.path, self.client.place(change.path)
        if _needs_note(change, original, result):
            if self.client.size(path) is not None and self.work.is_noted(path, place):
                return True
        elif change.kind == "delta" and self._is_original(path, original):
            return False
        elif self.client.size(path) == result.size and _is_proven(place, result, self.check):
            return True
        if change.kind == "delta" and not self._is_original(path, original):
            raise InstallationFailedError(
                f"{path} is damaged or was modified, so this game cannot be turned back. {_CHECK_THE_GAME}"
            )
        return False

    def _is_original(self, path: str, original: ConsistencyEntry | None) -> bool:
        """Return whether the file is the one the source client ships.

        One its list says nothing about passes: its result is proven anyway.
        """
        if original is None:
            return self.client.size(path) is not None
        return self.client.size(path) == original.size and _is_proven(self.client.place(path), original, self.check)

    def _make(self, change: _Change, original: ConsistencyEntry | None, wanted: ConsistencyEntry) -> None:
        """Make one file aside, prove it and move it into place."""
        self.check()
        result = self.work.folder / _RESULT_NAME
        if change.kind == "new":
            self._save(change, result, wanted.size)
        else:
            delta = self.work.blobs(change.blob)
            if change.member is not None:
                delta = self.work.folder / _DELTA_NAME
                self._save(change, delta, wanted.size + _DELTA_SLACK_BYTES)
            with _explained(change.path):
                # A few bytes can claim any size, so nothing is written for a delta that claims a wrong one.
                header = read_patch(delta)
                if (header.old_size, header.new_size) != (self.client.size(change.path), wanted.size):
                    raise PatchError("it is made for files of other sizes")
                apply_patch(self.client.place(change.path), delta, result)
        if result.stat().st_size != wanted.size or not _is_proven(result, wanted, self.check):
            raise InstallationFailedError(
                f"The patch did not make the right file for {change.path}, which was left as it is. {_CHECK_THE_GAME}"
            )
        if _needs_note(change, original, wanted):
            self.work.note(change.path, result)
        self.client.put(result, change.path)

    def _save(self, change: _Change, place: Path, limit: int) -> None:
        """Unpack what the patch holds for one file to ``place``, at most ``limit`` bytes."""
        blob = self.work.blobs(change.blob)
        with _explained(change.path), _opened(blob, change.member) as source, place.open("wb") as target:
            while piece := source.read(_CHUNK_BYTES):
                self.check()
                if target.tell() + len(piece) > limit:
                    raise PatchError("it holds more than it should")
                target.write(piece)
            target.flush()
            os.fsync(target.fileno())


@contextmanager
def _opened(blob: Path, member: ZipInfo | None) -> Generator[IO[bytes] | gzip.GzipFile]:
    """Open the plain content of a gzip file or of one member of a bundle."""
    if member is None:
        with gzip.open(blob, "rb") as stream:
            yield stream
    else:
        with ZipFile(blob) as bundle, bundle.open(member) as stream:
            yield stream


@contextmanager
def _explained(name: str) -> Generator[None]:
    """Turn what is wrong with a download into words a player understands."""
    try:
        yield
    except _UNREADABLE as error:
        raise InstallationFailedError(f"The patch for {name} is damaged: {error}") from error


def _tidy(folder: Path, kept: Path | None = None) -> None:
    """Remove what an interrupted call left in our own folder."""
    for left in folder.iterdir():
        if left != kept:
            left.unlink()


def _by_key(entries: Sequence[ConsistencyEntry]) -> dict[str, ConsistencyEntry]:
    """Return the entries by their path without casing."""
    return {entry.path.casefold(): entry for entry in entries}


def _is_provable(entry: ConsistencyEntry) -> bool:
    """Return whether the list says more about a file than its size."""
    return entry.checksum is not None or bool(entry.md5)


def _needs_note(change: _Change, original: ConsistencyEntry | None, result: ConsistencyEntry) -> bool:
    """Return whether the lists of both clients cannot tell if a file is the original or the result."""
    if original is None:
        return change.kind == "delta"
    if original.size != result.size or (original.md5 and result.md5 and original.md5 != result.md5):
        return False
    return None in (original.checksum, result.checksum) or original.checksum == result.checksum


def _is_proven(file: Path, entry: ConsistencyEntry, check: _Check) -> bool:
    """Return whether the content of ``file`` is the listed one, as far as the list tells."""
    total = 0
    md5 = hashlib.md5(usedforsecurity=False)
    with file.open("rb") as stream:
        while _is_provable(entry) and (piece := stream.read(_CHUNK_BYTES)):
            check()
            if entry.checksum is not None:
                total += sum(piece)
            if entry.md5:
                md5.update(piece)
    # The list holds the sum as a signed number of 32 bits.
    is_right = entry.checksum is None or (total - entry.checksum) % 2**32 == 0
    return is_right and entry.md5 in ("", md5.hexdigest())


def _line(path: str, file: Path) -> str:
    """Return the line that stands for ``file`` being the finished result for ``path``."""
    with file.open("rb") as stream:
        return f"{hashlib.file_digest(stream, 'sha256').hexdigest()} {path.casefold()}"
