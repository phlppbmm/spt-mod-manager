"""Applying HDiffPatch single-file patches ("HDIFF13&zstd") without the native tool.

The format is the one of HDiffPatch by housisong (MIT); this module is written
from the format and copies no code of it. A patch describes the new file from
start to end as a chain of stretches: a *cover* is made from a stretch of the
old file, everything between covers is supplied by the patch itself.

Layout: the kind, a zero byte, then integers in groups of 7 bits, highest
first: new size, old size, number of covers, and for each of four streams its
size and its zstd size (0 when it is stored as it is). The streams follow:

- covers: per cover the distance of its old position from the end of the cover
  before (the top bit is the sign), the supplied bytes before it, its length;
- control and values: a run-length code over the *whole* new file of what is
  added to the old bytes. The top two bits of a control number are the type of
  the run: 0, 255, one repeated value, or single values. Runs over supplied
  bytes are read and dropped;
- supplied: the bytes between the covers.

Patches are untrusted input. Nothing is allocated by a size a patch claims:
files and streams are read in pieces of ``_STEP`` bytes, and the zstd window is
limited to what hdiffz needs for the patches in use. The work is limited in
proportion to the size of the result, but that size itself is only a claim of
the patch: the caller has to judge it.
"""

import os
import secrets
import sys
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO, Final

from sptmod.core.errors import SptmodError

if TYPE_CHECKING:
    from backports import zstd
else:
    zstd = import_module("compression.zstd" if sys.version_info >= (3, 14) else "backports.zstd")

TEMP_PREFIX: Final = ".hdiff-"
_ZSTD_KIND: Final = b"HDIFF13&zstd"
_PLAIN_KIND: Final = b"HDIFF13&"
_STEP: Final = 1 << 18
_WINDOW_LOG_MAX: Final = 24
_HEADER_MAX: Final = 128
_NUMBER_LIMIT: Final = 1 << 63
_NUMBER_BYTES_MAX: Final = 10
_ALWAYS_ALLOWED: Final = 1 << 16
_FILL_OF_RUN: Final = (b"\0", b"\xff")
_RUN_OF_ONE_VALUE: Final = 2


class PatchError(SptmodError):
    """A patch is damaged or of an unsupported kind, or does not belong to the given file."""


@dataclass(frozen=True)
class PatchHeader:
    """What a patch says about itself: its kind and the sizes of the two files."""

    kind: str
    old_size: int
    new_size: int


def _require(condition: bool, message: str) -> None:
    """Raise ``PatchError`` with ``message`` unless ``condition`` holds."""
    if not condition:
        raise PatchError(message)


class _Stream:
    """One stream of a patch, handed out in pieces and unpacked on the way."""

    def __init__(self, file: BinaryIO, start: int, size: int, packed_size: int) -> None:
        self._file = file
        self._at = start
        self._end = start + (packed_size or size)
        self._to_come = size
        self._zstd: zstd.ZstdDecompressor | None = None
        if packed_size:
            limit: dict[int, int] = {zstd.DecompressionParameter.window_log_max: _WINDOW_LOG_MAX}
            self._zstd = zstd.ZstdDecompressor(options=limit)
        self._buffer = b""
        self._used = 0

    @property
    def position(self) -> int:
        """Where in the file a stream that is stored as it is has been read up to."""
        return self._at - len(self._buffer) + self._used

    def _stored(self) -> bytes:
        """The next bytes of the stream as they are in the file, empty at its end."""
        self._file.seek(self._at)
        piece = self._file.read(min(_STEP, self._end - self._at))
        self._at += len(piece)
        return piece

    def _unpacked(self) -> bytes:
        """The next bytes of the stream, empty at its end."""
        if self._zstd is None:
            return self._stored()
        piece = b""
        while not piece and not self._zstd.eof:
            source = self._stored() if self._zstd.needs_input else b""
            _require(bool(source) or not self._zstd.needs_input, "The patch ends inside compressed data.")
            try:
                piece = self._zstd.decompress(source, _STEP)
            except zstd.ZstdError as error:
                raise PatchError(f"The compressed data of the patch cannot be read: {error}") from error
        return piece

    def _refill(self) -> None:
        """Replace the used-up buffer by the next piece."""
        self._buffer = self._unpacked()
        self._used = 0
        self._to_come -= len(self._buffer)
        _require(bool(self._buffer), "The patch holds less data than it needs.")
        _require(self._to_come >= 0, "The patch holds more data than it announces.")

    def take(self, count: int) -> bytes:
        """The next ``count`` bytes, at most ``_STEP``."""
        piece = self._buffer[self._used : self._used + count]
        self._used += len(piece)
        while len(piece) < count:
            self._refill()
            more = self._buffer[: count - len(piece)]
            self._used = len(more)
            piece += more
        return piece

    def number(self, tag_bits: int = 0) -> tuple[int, int]:
        """The tag in the top ``tag_bits`` bits of the next integer, and the integer."""
        # Most numbers are one byte and a patch can hold millions of them.
        if self._used == len(self._buffer):
            self._refill()
        code = self._buffer[self._used]
        self._used += 1
        more = 0x80 >> tag_bits
        value = code & (more - 1)
        if code & more:
            value = self._longer_number(value)
        return code >> (8 - tag_bits), value

    def _longer_number(self, value: int) -> int:
        """Read the bytes behind the first one of an integer that has more."""
        for _ in range(_NUMBER_BYTES_MAX - 1):
            code = self.take(1)[0]
            value = value << 7 | code & 0x7F
            if code < 0x80:
                _require(value < _NUMBER_LIMIT, "The patch holds a number that is too large.")
                return value
        raise PatchError("The patch holds a number that does not end.")

    def finish(self) -> None:
        """Make sure that the stream was used up and ends where the patch says."""
        used_up = self._used == len(self._buffer) and self._to_come == 0
        _require(used_up and not self._unpacked() and self._at == self._end, "The patch has data left over.")
        _require(self._zstd is None or not self._zstd.unused_data, "The patch has compressed data left over.")


class _Differences:
    """What is added to the old bytes, decoded from the runs of a patch."""

    def __init__(self, control: _Stream, values: _Stream) -> None:
        self._control = control
        self._values = values
        self._left = 0
        self._fill: bytes | None = None

    def _next_run(self) -> None:
        """Read the length of the next run and the byte it repeats, None for single values."""
        run, length = self._control.number(2)
        self._left = length + 1
        if run < len(_FILL_OF_RUN):
            self._fill = _FILL_OF_RUN[run]
        else:
            self._fill = self._values.take(1) if run == _RUN_OF_ONE_VALUE else None

    def take(self, count: int) -> bytes | None:
        """The next ``count`` differences, None when all of them are zero."""
        pieces: list[bytes] = []
        changed = False
        while count:
            if not self._left:
                self._next_run()
            step = min(count, self._left)
            fill = self._fill
            pieces.append(self._values.take(step) if fill is None else fill * step)
            changed = changed or fill != b"\0"
            self._left -= step
            count -= step
        return b"".join(pieces) if changed else None

    def finish(self) -> None:
        """Make sure that no run is left over."""
        _require(not self._left, "The patch describes more bytes than the result has.")
        self._control.finish()
        self._values.finish()


@dataclass(frozen=True)
class _Patch:
    """An open patch: its header, the number of covers and its streams."""

    header: PatchHeader
    cover_count: int
    covers: _Stream
    differences: _Differences
    supplied: _Stream
    supplied_size: int

    def stretches(self) -> Iterator[tuple[int | None, int]]:
        """The stretches of the result in order: old position, None for supplied bytes, and length."""
        old_at = 0
        left = self.header.new_size
        for _ in range(self.cover_count):
            backwards, distance = self.covers.number(1)
            _, gap = self.covers.number()
            _, length = self.covers.number()
            old_at += -distance if backwards else distance
            left -= gap + length
            _require(left >= 0, "The patch describes more bytes than the result has.")
            _require(0 <= old_at <= self.header.old_size - length, "The patch needs bytes outside the old file.")
            _require(length > 0, "The patch has an empty cover.")
            if gap:
                yield None, gap
            yield old_at, length
            old_at += length
        yield None, left
        self.covers.finish()


def _parse(file: BinaryIO) -> _Patch:
    """Read the header of a patch and check that the sizes in it can be true."""
    file_size = os.fstat(file.fileno()).st_size
    kind = file.read(_HEADER_MAX).partition(b"\0")[0]
    kind_text = kind.decode("ascii", "backslashreplace")
    _require(kind in (_ZSTD_KIND, _PLAIN_KIND), f"This kind of patch is not supported: {kind_text!r}")
    start = len(kind) + 1
    head = _Stream(file, start, max(min(file_size, _HEADER_MAX) - start, 0), 0)
    new_size, old_size, cover_count, *sizes = (head.number()[1] for _ in range(11))
    # These limits keep the work in proportion to the result, whatever a small
    # patch unpacks to. hdiffz looks for matches of 5 bytes or more, so it
    # writes at most one cover per 5 bytes, and it joins neighbouring bytes to
    # runs, so its densest runs alternate between one byte and two zeros: 2
    # control bytes per 3 bytes. Three numbers describe a cover and need no
    # more bytes than the larger file size takes; the distance has one bit more
    # for its sign.
    most_covers = min(new_size, new_size // 4 + _ALWAYS_ALLOWED)
    most_control = min(new_size, new_size * 3 // 4 + _ALWAYS_ALLOWED)
    cover_bytes = 3 * (max(old_size, new_size).bit_length() // 7 + 1)
    limits = (cover_count * cover_bytes, most_control, new_size, new_size)
    start = head.position
    streams: list[_Stream] = []
    for size, packed_size, limit in zip(sizes[::2], sizes[1::2], limits, strict=True):
        _require(size <= limit and cover_count <= most_covers, "The sizes in the patch contradict each other.")
        _require(not packed_size or kind == _ZSTD_KIND, "The patch does not say how it is compressed.")
        streams.append(_Stream(file, start, size, packed_size))
        start += packed_size or size
    _require(start == file_size, "The patch is not as long as it says, so it is incomplete or damaged.")
    header = PatchHeader(kind_text, old_size, new_size)
    return _Patch(header, cover_count, streams[0], _Differences(streams[1], streams[2]), streams[3], sizes[6])


@contextmanager
def _opened(patch: Path) -> Generator[_Patch]:
    """Open a patch for reading."""
    with patch.open("rb") as file:
        yield _parse(file)


def _pieces(length: int) -> Iterator[tuple[int, int]]:
    """Cut a stretch into pieces of at most ``_STEP`` bytes: offset and length."""
    for offset in range(0, length, _STEP):
        yield offset, min(_STEP, length - offset)


def _add(old: bytes, differences: bytes) -> bytes:
    """Add two equally long byte strings byte by byte, each modulo 256.

    Both are added as one large integer. The top bit of every byte is left out
    of the addition, so nothing carries into the next byte, and put back with
    an exclusive or.
    """
    top = int.from_bytes(b"\x80" * len(old), "little")
    one = int.from_bytes(old, "little")
    other = int.from_bytes(differences, "little")
    changed_top = (one ^ other) & top
    total = (one | top) ^ top
    total += (other | top) ^ top
    return (total ^ changed_top).to_bytes(len(old), "little")


def _result(patch: _Patch, old: BinaryIO) -> Iterator[bytes]:
    """The new file in pieces, made from the old one."""
    for old_at, length in patch.stretches():
        for offset, step in _pieces(length):
            differences = patch.differences.take(step)
            if old_at is None:
                yield patch.supplied.take(step)
                continue
            old.seek(old_at + offset)
            piece = old.read(step)
            _require(len(piece) == step, "The old file got shorter while it was read.")
            yield piece if differences is None else _add(piece, differences)
    patch.differences.finish()
    patch.supplied.finish()


def read_patch(patch: Path) -> PatchHeader:
    """Read the kind of a patch and the sizes of the files it belongs to.

    Only the header is read, so damage further inside goes unnoticed.

    ``new_size`` is only a claim. A valid patch of a few dozen bytes can name,
    and make, a result of any size, by copying the old file over and over.
    Compare it with the size you expect or with the free space on the disk
    before you call ``apply_patch``.

    Raises:
        PatchError: the file is no patch, of an unsupported kind or incomplete.
        OSError: the file cannot be read.
    """
    with _opened(patch) as opened:
        return opened.header


def apply_patch(old: Path, patch: Path, new: Path) -> None:
    """Make the file ``new`` from the untouched original ``old`` and a patch.

    The result is written next to ``new``, flushed to the disk and moved into
    place, replacing a file that is there. On any failure, an interrupt
    included, ``new`` stays as it was and the file next to it is removed; only
    a process that is killed leaves it, its name starts with ``TEMP_PREFIX``.

    There is no limit on the size of the result: this writes as many bytes as
    the patch claims in its header, up to a full disk. The caller has to compare
    ``read_patch(patch).new_size`` with the size it expects or the space it has.

    A patch holds no checksum. An original of the right size with other content
    gives a wrong result without an error.

    Raises:
        PatchError: the patch is damaged or of an unsupported kind, ``old`` has
            another size than the patch expects, or ``new`` is one of the two
            files that are read.
        OSError: a file cannot be read or written.
    """
    overwrites = new.exists() and (new.samefile(old) or new.samefile(patch))
    _require(not overwrites, "The result would overwrite a file it is made from.")
    with _opened(patch) as opened, old.open("rb") as source:
        old_size = os.fstat(source.fileno()).st_size
        expected = opened.header.old_size
        _require(old_size == expected, f"The patch is for a file of {expected} bytes, this one has {old_size}.")
        temporary = new.with_name(f"{TEMP_PREFIX}{secrets.token_hex(8)}.tmp")
        try:
            with temporary.open("xb") as target:
                target.writelines(_result(opened, source))
                target.flush()
                os.fsync(target.fileno())
                written = os.fstat(target.fileno()).st_size
            _require(written == opened.header.new_size, "The result does not have the size the patch names.")
            temporary.replace(new)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise


def is_result_of(patch: Path, file: Path) -> bool:
    """Whether ``file`` is what ``patch`` makes, as far as the patch alone can tell.

    True when ``file`` has the size of the result and holds every byte the
    patch supplies itself. Bytes made from the old file cannot be checked, so
    the proof is as strong as the share the patch supplies. A patch that
    supplies nothing proves nothing: the answer is False then.

    Raises:
        PatchError: the patch is damaged or of an unsupported kind.
        OSError: a file cannot be read.
    """
    with _opened(patch) as opened, file.open("rb") as candidate:
        size = os.fstat(candidate.fileno()).st_size
        if size != opened.header.new_size or not opened.supplied_size:
            return False
        at = 0
        for old_at, length in opened.stretches():
            if old_at is None:
                candidate.seek(at)
                for _, step in _pieces(length):
                    if candidate.read(step) != opened.supplied.take(step):
                        return False
            at += length
        opened.supplied.finish()
        return True
