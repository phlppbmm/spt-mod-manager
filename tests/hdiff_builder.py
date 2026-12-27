"""Builder for HDiffPatch single-file patches ("HDIFF13&zstd"), the test side of ``sptmod.core.hdiff``.

Written to the format as upstream HDiffPatch reads it, not to the reader under
test; ``test_hdiff`` also holds patches made by the real hdiffz tool, so the
two cannot share one misunderstanding. ``build_patch`` is all most tests need;
``PatchParts`` lets a test damage one field and encode the rest unchanged.
"""

import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from importlib import import_module
from itertools import groupby
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from backports import zstd
else:
    zstd = import_module("compression.zstd" if sys.version_info >= (3, 14) else "backports.zstd")

ZSTD_KIND: Final = b"HDIFF13&zstd"
STREAMS: Final = ("covers", "control", "values", "supplied")
_KEY: Final = 8
_RUN: Final = 4


def number(value: int, tag: int = 0, tag_bits: int = 0) -> bytes:
    """Encode an integer in groups of 7 bits, highest first, behind ``tag_bits`` bits of tag."""
    groups = [value & 0x7F]
    value >>= 7
    while value:
        groups.insert(0, value & 0x7F)
        value >>= 7
    if groups[0] >= 1 << (7 - tag_bits):
        groups.insert(0, 0)
    encoded = bytearray(group | 0x80 for group in groups)
    encoded[-1] &= 0x7F
    if len(encoded) > 1:
        encoded[0] = groups[0] | 0x80 >> tag_bits
    encoded[0] |= tag << (8 - tag_bits) if tag_bits else 0
    return bytes(encoded)


@dataclass(frozen=True)
class Cover:
    """A stretch of the new file that is made from a stretch of the old one."""

    old_at: int
    new_at: int
    length: int


@dataclass
class PatchParts:
    """The fields of one patch before they are encoded.

    Attributes:
        packed: The streams stored as zstd; the others are stored as they are.
        claimed: Stream sizes to write into the header instead of the real ones.
    """

    old_size: int
    new_size: int
    cover_count: int = 0
    covers: bytes = b""
    control: bytes = b""
    values: bytes = b""
    supplied: bytes = b""
    kind: bytes = ZSTD_KIND
    packed: frozenset[str] = frozenset()
    claimed: dict[str, int] = field(default_factory=dict[str, int])

    def encode(self) -> bytes:
        """The patch file these parts describe."""
        header = self.kind + b"\0" + number(self.new_size) + number(self.old_size) + number(self.cover_count)
        body = b""
        contents = (self.covers, self.control, self.values, self.supplied)
        for name, content in zip(STREAMS, contents, strict=True):
            stored = zstd.compress(content) if name in self.packed else content
            header += number(self.claimed.get(name, len(content)))
            header += number(len(stored) if name in self.packed else 0)
            body += stored
        return header + body


def encode_covers(covers: Sequence[Cover]) -> bytes:
    """Encode covers as distances from the end of the cover before."""
    encoded = b""
    old_end = new_end = 0
    for cover in covers:
        distance = cover.old_at - old_end
        encoded += number(abs(distance), int(distance < 0), 1)
        encoded += number(cover.new_at - new_end) + number(cover.length)
        old_end, new_end = cover.old_at + cover.length, cover.new_at + cover.length
    return encoded


def encode_differences(differences: bytes) -> tuple[bytes, bytes]:
    """Encode what is added to the old bytes as runs: the control stream and the value stream."""
    control = values = literal = b""
    for value, group in groupby(differences):
        length = len(list(group))
        if value not in (0, 255) and length < _RUN:
            literal += bytes([value]) * length
            continue
        if literal:
            control += number(len(literal) - 1, 3, 2)
            values += literal
            literal = b""
        control += number(length - 1, {0: 0, 255: 1}.get(value, 2), 2)
        values += b"" if value in (0, 255) else bytes([value])
    if literal:
        control += number(len(literal) - 1, 3, 2)
        values += literal
    return control, values


def patch_parts(old: bytes, new: bytes, covers: Sequence[Cover]) -> PatchParts:
    """The parts of the patch that makes ``new`` from ``old`` with exactly these covers."""
    differences = bytearray(len(new))
    supplied = b""
    end = 0
    for cover in covers:
        supplied += new[end : cover.new_at]
        end = cover.new_at + cover.length
        pairs = zip(new[cover.new_at : end], old[cover.old_at : cover.old_at + cover.length], strict=True)
        differences[cover.new_at : end] = bytes((after - before) % 256 for after, before in pairs)
    control, values = encode_differences(bytes(differences))
    return PatchParts(
        old_size=len(old),
        new_size=len(new),
        cover_count=len(covers),
        covers=encode_covers(covers),
        control=control,
        values=values,
        supplied=supplied + new[end:],
    )


def find_covers(old: bytes, new: bytes) -> list[Cover]:
    """Find stretches of ``new`` that resemble ``old``, allowing single changed bytes inside them."""
    places: dict[bytes, int] = {}
    for at in range(len(old) - _KEY + 1):
        places.setdefault(old[at : at + _KEY], at)
    covers: list[Cover] = []
    at = 0
    while at < len(new):
        old_at = places.get(new[at : at + _KEY])
        if old_at is None:
            at += 1
            continue
        length = _KEY
        while _resembles(old[old_at + length :][:_KEY], new[at + length :][:_KEY]):
            length += _KEY
        covers.append(Cover(old_at, at, length))
        at += length
    return covers


def _resembles(before: bytes, after: bytes) -> bool:
    """Whether two pieces are complete and differ in at most half of their bytes."""
    if len(before) < _KEY or len(after) < _KEY:
        return False
    return 2 * sum(one != other for one, other in zip(before, after, strict=True)) <= _KEY


def build_patch(old: bytes, new: bytes) -> bytes:
    """A valid patch that makes ``new`` from ``old``.

    Like hdiffz it stores a stream as zstd only where that saves space.
    """
    parts = patch_parts(old, new, find_covers(old, new))
    contents = zip(STREAMS, (parts.covers, parts.control, parts.values, parts.supplied), strict=True)
    parts.packed = frozenset(name for name, content in contents if len(zstd.compress(content)) < len(content))
    return parts.encode()
