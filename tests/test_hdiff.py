"""Tests for reading and applying HDiffPatch patches (``sptmod.core.hdiff``).

Two independent sources of patches: ``GOLDEN`` holds the output of the real
upstream hdiffz 5.1.3 for synthetic data, and ``hdiff_builder`` builds the
shapes hdiffz does not produce on demand, damaged ones among them.
"""

import base64
import os
import random
from collections.abc import Callable, Sequence
from itertools import combinations
from pathlib import Path
from typing import Final

import pytest

from hdiff_builder import STREAMS, Cover, PatchParts, build_patch, encode_covers, number, patch_parts
from sptmod.core.hdiff import PatchError, PatchHeader, apply_patch, is_result_of, read_patch

OLD: Final = random.Random(5).randbytes(3000)
WORDS: Final = b"text " * 400
MOVED: Final = OLD[2000:] + OLD[:1000] + WORDS + OLD[1000:2000]


def _edited() -> bytes:
    """``OLD`` with small changes: pairs of values, runs of minus one and runs of seven."""
    changes = bytearray(len(OLD))
    for at in range(100, 900, 80):
        changes[at : at + 2] = (5, 9)
    for at in range(1000, 1800, 80):
        changes[at : at + 6] = b"\xff" * 6
    for at in range(2000, 2800, 80):
        changes[at : at + 6] = b"\x07" * 6
    return bytes((value + change) % 256 for value, change in zip(OLD, changes, strict=True))


EDITED: Final = _edited()

# Made with hdiffz 5.1.3: "-s-64 -c-zstd-21-24 -d" (the options SPT uses) for
# small, moved, from-empty and to-empty, "-m -c-zstd-21-24 -d" for edited and
# "-m -d" for plain. The control stream of the last two has all four run types.
GOLDEN: Final = {
    "small": (
        "SERJRkYxMyZ6c3RkACMhAAAAAgAAACMAICJoZWxsbyBXb3JsZCwgdGhpcyB3YXMgYSBzbWFsbCBmaWxlIQ=="
    ),
    "moved": (
        "SERJRkYxMyZ6c3RkAKcIlzgDDwADAAAAj1CAFk9QAIdo1zgAh2gAj1CHaCCnByi1L/1g0AZlAAAodGV4dCABAMjjL1o="
    ),
    "edited": (
        "SERJRkYxMyZ6c3RkAJc4lzgTQzRWIxsaCAAotS/9IENdAQBCwgcOwGsNorWqxNY/jr93e6aihTDILRq7zely6z4jANQBAwA5TwEl"
        "UVG+KLUv/SBW1QAAiCEzwSBNITFFIEkiEYUgSSJhA0AFQAGLigsotS/9IBuNAABYBQkHBwcHBwcHBwcBACEOCwV6UzC30QRk"
    ),
    "plain": (
        "SERJRkYxMyYAlziXOBNDAFYAGwAIAAAAZAICUAAATgAAgXIAAE4AAIFyAACBMgAAVgAASgAAgXYAAEoAAIF2AACCEgAAgSYAAEoA"
        "AIF2AABKAACBIAYGghIhM8EgTcEgTcEgTcEgTcEgTcEgTcEgTcEgTcEhMUUgSUUgSUUgSUUgSUUgSUUgSUUgSUUgSUUgSUUiEYUg"
        "SYUgSYUgSYUgSYUgSYUgSYUgSYUgSYUiYQUJBQkFCQUJBQkFCQUJBQkFCQcHBwcHBwcHBwV6UzC30QRk"
    ),
    "from-empty": (
        "SERJRkYxMyZ6c3RkAI9QAAAAAAIAAACPUIAWL08otS/9YNAGZQAAKHRleHQgAQDI4y9a"
    ),
    "to-empty": (
        "SERJRkYxMyZ6c3RkAACXOAAAAAAAAAAAAA=="
    ),
}
GOLDEN_FILES: Final = {
    "small": (b"hello world, this is a small file", b"hello World, this was a small file!"),
    "moved": (OLD, MOVED),
    "edited": (OLD, EDITED),
    "plain": (OLD, EDITED),
    "from-empty": (b"", WORDS),
    "to-empty": (OLD, b""),
}

type Apply = Callable[[bytes, bytes], bytes]


@pytest.fixture(name="apply")
def fixture_apply(tmp_path: Path) -> Apply:
    """Apply a patch to an old file, both given as bytes, and return the new file."""

    def run(old: bytes, patch: bytes) -> bytes:
        (tmp_path / "old").write_bytes(old)
        (tmp_path / "patch").write_bytes(patch)
        apply_patch(tmp_path / "old", tmp_path / "patch", tmp_path / "new")
        assert sorted(path.name for path in tmp_path.iterdir()) == ["new", "old", "patch"]
        return (tmp_path / "new").read_bytes()

    return run


def _refused(folder: Path, old: bytes, patch: bytes) -> str:
    """Apply a patch that must fail and return the message; the existing target must survive, alone."""
    (folder / "old").write_bytes(old)
    (folder / "patch").write_bytes(patch)
    (folder / "new").write_bytes(b"before")
    with pytest.raises(PatchError) as caught:
        apply_patch(folder / "old", folder / "patch", folder / "new")
    assert (folder / "new").read_bytes() == b"before"
    assert sorted(path.name for path in folder.iterdir()) == ["new", "old", "patch"]
    return str(caught.value)


@pytest.mark.parametrize("name", list(GOLDEN))
def test_patch_of_the_real_tool_gives_its_new_file(apply: Apply, name: str) -> None:
    """Apply a patch made by upstream hdiffz; the result is the file it was made
    from, because only the real tool proves that the format is understood."""
    old, new = GOLDEN_FILES[name]
    assert apply(old, base64.b64decode(GOLDEN[name])) == new


@pytest.mark.parametrize(
    ("name", "kind"), [("moved", "HDIFF13&zstd"), ("small", "HDIFF13&zstd"), ("plain", "HDIFF13&")]
)
def test_header_names_kind_and_sizes(tmp_path: Path, name: str, kind: str) -> None:
    """Read only the header of real patches; kind and both sizes are right, because
    callers decide from them before any file is written."""
    old, new = GOLDEN_FILES[name]
    (tmp_path / "patch").write_bytes(base64.b64decode(GOLDEN[name]))
    assert read_patch(tmp_path / "patch") == PatchHeader(kind, len(old), len(new))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param(OLD, OLD, id="unchanged"),
        pytest.param(OLD, MOVED, id="moved-backwards"),
        pytest.param(OLD, EDITED, id="every-run-type"),
        pytest.param(OLD, OLD[:1500] * 2, id="same-source-twice"),
        pytest.param(OLD, random.Random(6).randbytes(900), id="all-supplied"),
        pytest.param(b"", WORDS, id="from-empty"),
        pytest.param(OLD, b"", id="to-empty"),
        pytest.param(b"", b"", id="both-empty"),
    ],
)
def test_built_patch_gives_its_new_file(apply: Apply, old: bytes, new: bytes) -> None:
    """Apply a patch of the test-side encoder; the result is the new file, because
    other tests use that encoder in place of the real tool."""
    assert apply(old, build_patch(old, new)) == new


@pytest.mark.parametrize(
    "packed",
    [names for count in range(len(STREAMS) + 1) for names in combinations(STREAMS, count)],
    ids=lambda names: "+".join(names) or "none",
)
def test_every_stream_may_be_stored_or_compressed(apply: Apply, packed: Sequence[str]) -> None:
    """Store any subset of the four streams as zstd and the rest as they are; the
    result stays the same, because hdiffz decides per stream what is smaller."""
    new = EDITED[:1500] + WORDS + EDITED[1500:]
    parts = patch_parts(OLD, new, [Cover(0, 0, 1500), Cover(1500, 1500 + len(WORDS), 1500)])
    parts.packed = frozenset(packed)
    assert apply(OLD, parts.encode()) == new


def test_adjacent_covers_and_runs_across_their_border(apply: Apply) -> None:
    """Two covers touch, the second goes back in the old file, and one run of
    differences spans both; the run continues over the border, because runs are
    counted over the new file and know nothing of covers."""
    new = bytes((value + 7) % 256 for value in OLD[500:900] + OLD[100:400])
    assert apply(OLD, patch_parts(OLD, new, [Cover(500, 0, 400), Cover(100, 400, 300)]).encode()) == new


def test_runs_over_supplied_bytes_are_dropped(apply: Apply) -> None:
    """The control stream gives differences for supplied bytes as well; they are
    read but not added, because upstream skips them there."""
    parts = patch_parts(OLD[:4], b"ab" + OLD[:4], [Cover(0, 2, 4)])
    parts.control = number(2, 3, 2) + number(2, 0, 2)
    parts.values = b"\x01\x02\x03"
    assert apply(OLD[:4], parts.encode()) == b"ab" + bytes([(OLD[0] + 3) % 256]) + OLD[1:4]


@pytest.mark.parametrize("packed", [(), STREAMS], ids=["stored", "compressed"])
def test_file_larger_than_one_piece(apply: Apply, packed: Sequence[str]) -> None:
    """Patch files of 700 kB with long covers, differences and supplied stretches;
    the result is right, because every stretch is then put together from pieces."""
    old = random.Random(7).randbytes(700_000)
    table = bytes(range(256))
    new = old[:300_000].translate(table[9:] + table[:9]) + random.Random(8).randbytes(300_000) + old[300_000:]
    parts = patch_parts(old, new, [Cover(0, 0, 300_000), Cover(300_000, 600_000, 400_000)])
    # Differences as single values, so that they too are longer than one piece.
    parts.control = number(299_999, 3, 2) + number(699_999, 0, 2)
    parts.values = b"\x09" * 300_000
    parts.packed = frozenset(packed)
    assert apply(old, parts.encode()) == new


def test_existing_target_is_replaced(apply: Apply, tmp_path: Path) -> None:
    """The target exists; it holds the result afterwards, because patching again
    has to work without deleting anything first."""
    (tmp_path / "new").write_bytes(b"before" * 1000)
    assert apply(OLD, build_patch(OLD, MOVED)) == MOVED


@pytest.mark.parametrize("target", ["old", "patch"])
@pytest.mark.parametrize("linked", [False, True], ids=["same-path", "link"])
def test_target_that_is_an_input_is_refused(tmp_path: Path, target: str, linked: bool) -> None:
    """The target is the old file or the patch, directly or through a hard link;
    nothing is written, because the original cannot be made again."""
    contents = {"old": OLD, "patch": build_patch(OLD, MOVED)}
    for name, content in contents.items():
        (tmp_path / name).write_bytes(content)
    new = tmp_path / target
    if linked:
        new = tmp_path / "other"
        new.hardlink_to(tmp_path / target)
    with pytest.raises(PatchError, match="overwrite"):
        apply_patch(tmp_path / "old", tmp_path / "patch", new)
    assert {name: (tmp_path / name).read_bytes() for name in contents} == contents


@pytest.mark.parametrize("old", [OLD[:-1], OLD + b"x"], ids=["shorter", "longer"])
def test_old_file_of_another_size_is_refused(tmp_path: Path, old: bytes) -> None:
    """The old file is one byte off; the patch is refused and names both sizes,
    because it belongs to another version of the file."""
    message = _refused(tmp_path, old, build_patch(OLD, MOVED))
    assert str(len(old)) in message
    assert str(len(OLD)) in message


@pytest.mark.parametrize("error", [KeyboardInterrupt, OSError], ids=["interrupt", "disk-error"])
def test_failure_while_writing_leaves_no_trace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[BaseException]
) -> None:
    """The system fails, or the user interrupts, when the result is flushed to the
    disk; the error passes through, the target is untouched and the unfinished
    file is gone, because a half-written game file would not start."""

    def fail(_descriptor: int) -> None:
        raise error

    (tmp_path / "old").write_bytes(OLD)
    (tmp_path / "patch").write_bytes(build_patch(OLD, MOVED))
    (tmp_path / "new").write_bytes(b"before")
    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(error):
        apply_patch(tmp_path / "old", tmp_path / "patch", tmp_path / "new")
    assert (tmp_path / "new").read_bytes() == b"before"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["new", "old", "patch"]


def test_missing_files_are_system_errors(tmp_path: Path) -> None:
    """Patch, old file or candidate is missing; the system's own error passes
    through, because that is no statement about the patch."""
    (tmp_path / "patch").write_bytes(build_patch(OLD, MOVED))
    with pytest.raises(FileNotFoundError):
        read_patch(tmp_path / "missing")
    with pytest.raises(FileNotFoundError):
        apply_patch(tmp_path / "missing", tmp_path / "patch", tmp_path / "new")
    with pytest.raises(FileNotFoundError):
        is_result_of(tmp_path / "patch", tmp_path / "missing")


@pytest.mark.parametrize(
    "kind",
    [
        pytest.param(b"HDIFFSF20&zstd", id="single-stream"),
        pytest.param(b"HDIFFW26&zstd&xxh128", id="window"),
        pytest.param(b"HDIFF19&zstd&fadler64", id="folder"),
        pytest.param(b"HDIFF13&zlib", id="zlib"),
        pytest.param(b"HDIFF13&lzma2", id="lzma2"),
        pytest.param(b"HDIFF13&zstd&crc32", id="checksum"),
        pytest.param(b"HDIFF13", id="no-compressor-field"),
        pytest.param(b"BSDIFF40", id="bsdiff"),
        pytest.param(b"\xff" * 300, id="no-patch"),
        pytest.param(b"", id="empty-kind"),
    ],
)
def test_other_kinds_are_refused(tmp_path: Path, kind: bytes) -> None:
    """A file says it is of another kind while the rest would be readable; it is
    refused already by the header, because guessing would write a wrong file."""
    parts = patch_parts(OLD, OLD, [Cover(0, 0, len(OLD))])
    parts.kind = kind
    assert "not supported" in _refused(tmp_path, OLD, parts.encode())
    with pytest.raises(PatchError):
        read_patch(tmp_path / "patch")


def _parts(packed: Sequence[str] = ()) -> PatchParts:
    """A patch with two covers, all run types and supplied bytes, to be damaged."""
    parts = patch_parts(OLD, EDITED + WORDS, [Cover(0, 0, 1500), Cover(1500, 1500, 1500)])
    parts.packed = frozenset(packed)
    return parts


@pytest.mark.parametrize("packed", [(), STREAMS], ids=["stored", "compressed"])
def test_truncated_patch_is_refused_at_every_length(tmp_path: Path, packed: Sequence[str]) -> None:
    """Cut a patch after every number of bytes up to 300, then after every 60th, and
    before its last byte; each is refused already by the header, because an
    interrupted download must not reach the game."""
    patch = _parts(packed).encode()
    for length in [*range(min(300, len(patch))), *range(300, len(patch), 60), len(patch) - 1]:
        (tmp_path / "patch").write_bytes(patch[:length])
        with pytest.raises(PatchError):
            read_patch(tmp_path / "patch")


def test_bytes_behind_the_patch_are_refused(tmp_path: Path) -> None:
    """One byte follows the last stream; the patch is refused, because its header
    describes the whole file."""
    assert "not as long" in _refused(tmp_path, OLD, _parts().encode() + b"\0")


@pytest.mark.parametrize("packed", [(), STREAMS], ids=["stored", "compressed"])
@pytest.mark.parametrize("name", STREAMS)
@pytest.mark.parametrize("change", ["shorter", "longer"])
def test_stream_with_the_wrong_amount_of_data_is_refused(
    tmp_path: Path, packed: Sequence[str], name: str, change: str
) -> None:
    """One stream lacks its last byte or has one too many, with a header that
    agrees; the patch is refused, because then the result cannot be right."""
    parts = _parts(packed)
    content = getattr(parts, name)
    setattr(parts, name, content[:-1] if change == "shorter" else content + b"\x01")
    _refused(tmp_path, OLD, parts.encode())


@pytest.mark.parametrize("name", STREAMS)
@pytest.mark.parametrize("by", [-1, 1])
def test_stream_that_unpacks_to_another_size_is_refused(tmp_path: Path, name: str, by: int) -> None:
    """The header names one byte more or less than a compressed stream holds; the
    patch is refused, because upstream uses that size to find the end."""
    parts = _parts(STREAMS)
    parts.claimed = {name: len(getattr(parts, name)) + by}
    _refused(tmp_path, OLD, parts.encode())


def _with_raw(parts: PatchParts, supplied: bytes) -> bytes:
    """A patch of supplied bytes only, whose compressed form is replaced by ``supplied``."""
    parts.packed = frozenset()
    head = parts.kind + b"\0" + number(parts.new_size) + number(parts.old_size) + number(0)
    sizes = number(0) * 2 + number(len(parts.control)) + number(0) * 3
    sizes += number(len(parts.supplied)) + number(len(supplied))
    return head + sizes + parts.control + supplied


# Hand-made zstd frames: magic, header with a window of 2 ** 24 or 2 ** 25
# bytes, and one last block that repeats "x" 1000 times.
FRAME: Final = bytes.fromhex("28b52ffd00") + b"\x70" + (1000 << 3 | 1 << 1 | 1).to_bytes(3, "little") + b"x"
WIDE_FRAME: Final = FRAME[:5] + b"\x78" + FRAME[6:]


@pytest.mark.parametrize(
    ("supplied", "message"),
    [
        pytest.param(b"no zstd data", "cannot be read", id="no-zstd"),
        pytest.param(FRAME[:-1], "ends inside", id="incomplete"),
        pytest.param(FRAME + b"y", "left over", id="bytes-behind-it"),
        pytest.param(FRAME * 2, "left over", id="second-frame"),
        pytest.param(WIDE_FRAME, "cannot be read", id="window-too-large"),
    ],
)
def test_broken_compressed_data_is_refused(tmp_path: Path, supplied: bytes, message: str) -> None:
    """The compressed bytes of a stream are damaged, end early, go on after their
    end or demand a window of 32 MiB; each is refused with its reason, because a
    damaged patch must not decide how much memory is used."""
    assert message in _refused(tmp_path, b"", _with_raw(patch_parts(b"", b"x" * 1000, []), supplied))


def test_largest_window_in_use_is_accepted(apply: Apply) -> None:
    """The same frame with a window of 16 MiB is applied, because the patches SPT
    publishes are made with exactly that window."""
    new = b"x" * 1000
    assert apply(b"", _with_raw(patch_parts(b"", new, []), FRAME)) == new


@pytest.mark.parametrize(
    ("covers", "message"),
    [
        pytest.param([Cover(0, 0, 11)], "outside the old file", id="behind-the-old-file"),
        pytest.param([Cover(-1, 0, 5)], "outside the old file", id="before-the-old-file"),
        pytest.param([Cover(0, 0, 9), Cover(0, 9, 9)], "than the result has", id="behind-the-new-file"),
        pytest.param([Cover(0, 13, 1)], "than the result has", id="starts-behind-the-new-file"),
    ],
)
def test_cover_outside_the_files_is_refused(tmp_path: Path, covers: Sequence[Cover], message: str) -> None:
    """A cover reaches beyond the old file of 10 or the new file of 12 bytes; the
    patch is refused, because it would read or write somewhere else."""
    parts = PatchParts(10, 12, len(covers), encode_covers(covers), number(11, 0, 2), b"", b"x" * 12)
    assert message in _refused(tmp_path, b"0123456789", parts.encode())


def test_cover_without_bytes_is_refused(tmp_path: Path) -> None:
    """A cover of length 0 stands between two real ones; the patch is refused,
    because hdiffz never writes one and any number of them costs time but makes
    no byte of the result."""
    parts = patch_parts(OLD, OLD, [Cover(0, 0, 1000), Cover(1000, 1000, 0), Cover(1000, 1000, 2000)])
    assert "empty" in _refused(tmp_path, OLD, parts.encode())


def _dense(new_size: int, cover_count: int, length: int) -> PatchParts:
    """A patch of equally long covers in a row that copy the old file."""
    covers = (number(0) * 2 + number(length)) * cover_count
    control = number(new_size - 1, 0, 2)
    return PatchParts(new_size, new_size, cover_count, covers, control, packed=frozenset(["covers"]))


def test_densest_covers_of_the_real_tool_are_accepted(apply: Apply) -> None:
    """100,000 covers of 5 bytes, the shortest match hdiffz looks for, make a file
    of 500 kB; the patch is applied, because refusing a genuine one is worse than
    a slow one."""
    old = random.Random(9).randbytes(500_000)
    assert apply(old, _dense(len(old), 100_000, 5).encode()) == old


def test_more_covers_than_any_real_patch_has_are_refused(tmp_path: Path) -> None:
    """The header announces more than one cover per 4 bytes beyond the fixed
    allowance; it is refused before any cover is read, because a few bytes of
    compressed data could otherwise keep the program busy for minutes."""
    (tmp_path / "patch").write_bytes(_dense(500_000, 500_000 // 4 + 65_537, 1).encode())
    with pytest.raises(PatchError, match="contradict"):
        read_patch(tmp_path / "patch")


def test_densest_runs_of_the_real_tool_are_accepted(apply: Apply) -> None:
    """Every third byte changes, so runs of one value and of two zeros alternate;
    the patch is applied, because hdiffz can write that and nothing denser."""
    old = random.Random(10).randbytes(600_000)
    new = bytearray(old)
    new[::3] = bytes((value + 7) % 256 for value in old[::3])
    parts = PatchParts(len(old), len(old), 1, encode_covers([Cover(0, 0, len(old))]))
    parts.control, parts.values = b"\x80\x01" * 200_000, b"\x07" * 200_000
    assert apply(old, parts.encode()) == new


def test_more_runs_than_any_real_patch_has_are_refused(tmp_path: Path) -> None:
    """The control stream announces one run per result byte; it is refused before
    any run is read, because hdiffz joins neighbours to longer runs and a few
    compressed bytes could otherwise keep the program busy for minutes."""
    parts = PatchParts(0, 600_000, control=b"\0" * 600_000, supplied=b"x" * 600_000)
    parts.packed = frozenset(["control", "supplied"])
    (tmp_path / "patch").write_bytes(parts.encode())
    with pytest.raises(PatchError, match="contradict"):
        read_patch(tmp_path / "patch")


def test_padded_cover_numbers_are_refused(tmp_path: Path) -> None:
    """The numbers of one cover are padded to more bytes than the file sizes can
    need; the patch is refused, because padding costs time and hdiffz pads only
    the sizes in the header."""
    parts = _dense(100, 1, 100)
    parts.covers = b"\x40\x80\x00" + b"\x80\x80\x00" + b"\x80\x80\x64"
    assert "contradict" in _refused(tmp_path, OLD[:100], parts.encode())


def test_number_of_ten_bytes_is_read_and_a_longer_one_refused(tmp_path: Path) -> None:
    """The length of a run is padded to 10 and to 11 bytes; only the first is read,
    because 10 bytes hold every number the format allows."""
    parts = PatchParts(0, 100, control=b"\x20" + b"\x80" * 8 + b"\x63", supplied=OLD[:100])
    assert _is_result(tmp_path, parts.encode(), OLD[:100])
    (tmp_path / "empty").write_bytes(b"")
    apply_patch(tmp_path / "empty", tmp_path / "patch", tmp_path / "file")
    parts.control = b"\x20" + b"\x80" * 9 + b"\x63"
    (tmp_path / "patch").write_bytes(parts.encode())
    with pytest.raises(PatchError, match="number"):
        apply_patch(tmp_path / "empty", tmp_path / "patch", tmp_path / "file")


def test_run_beyond_the_result_is_refused(tmp_path: Path) -> None:
    """The last run is longer than the rest of the new file; the patch is refused,
    because its parts do not describe the same file."""
    parts = PatchParts(0, 5, control=number(5, 0, 2), supplied=b"12345")
    assert "more bytes than the result" in _refused(tmp_path, b"", parts.encode())


@pytest.mark.parametrize(
    "parts",
    [
        pytest.param(PatchParts(0, 5, control=number(4, 0, 2), supplied=b"1" * 6), id="more-supplied-than-result"),
        pytest.param(PatchParts(0, 5, cover_count=6, supplied=b"12345"), id="more-covers-than-bytes"),
        pytest.param(PatchParts(0, 5, covers=b"\0", supplied=b"12345"), id="cover-data-without-covers"),
        pytest.param(PatchParts(0, 1 << 62, claimed={"supplied": 1 << 62}), id="huge-sizes"),
        pytest.param(PatchParts(0, 1 << 63), id="number-too-large"),
        pytest.param(PatchParts(0, 5, kind=b"HDIFF13&", packed=frozenset(["supplied"])), id="unnamed-compressor"),
    ],
)
def test_impossible_header_is_refused_at_once(tmp_path: Path, parts: PatchParts) -> None:
    """The header claims sizes that cannot be true, up to 2 ** 63 bytes; reading it
    fails, because nothing may be reserved or started by such a claim."""
    (tmp_path / "patch").write_bytes(parts.encode())
    with pytest.raises(PatchError):
        read_patch(tmp_path / "patch")


def test_huge_result_does_not_reserve_memory(tmp_path: Path) -> None:
    """The patch truthfully parses but promises 2 ** 62 bytes it does not hold; it
    fails and removes what it wrote, because the size is only a claim."""
    parts = PatchParts(0, 1 << 62, control=number((1 << 62) - 1, 0, 2), supplied=b"12345")
    assert "less data" in _refused(tmp_path, b"", parts.encode())


def _is_result(folder: Path, patch: bytes, file: bytes) -> bool:
    """Ask whether a file is the result of a patch, both given as bytes."""
    (folder / "patch").write_bytes(patch)
    (folder / "file").write_bytes(file)
    return is_result_of(folder / "patch", folder / "file")


@pytest.mark.parametrize("name", ["small", "moved", "edited", "from-empty"])
def test_result_of_a_real_patch_is_recognised(tmp_path: Path, name: str) -> None:
    """Compare the new file, and the new file with one supplied byte changed, with
    the patch of the real tool; only the first is its result."""
    _, new = GOLDEN_FILES[name]
    patch = base64.b64decode(GOLDEN[name])
    assert _is_result(tmp_path, patch, new)
    changed = bytearray(new)
    changed[{"moved": 2500, "edited": 100}.get(name, 0)] ^= 1
    assert not _is_result(tmp_path, patch, bytes(changed))


def test_original_of_the_same_size_is_not_the_result(tmp_path: Path) -> None:
    """Old and new file have the same size and differ in supplied bytes; the old one
    is not taken for the result, because the size alone never tells."""
    new = OLD[:1000] + bytes(500) + OLD[1500:]
    patch = patch_parts(OLD, new, [Cover(0, 0, 1000), Cover(1500, 1500, 1500)]).encode()
    assert _is_result(tmp_path, patch, new)
    assert not _is_result(tmp_path, patch, OLD)


def test_changed_bytes_from_the_old_file_go_unnoticed(tmp_path: Path) -> None:
    """A byte made from the old file differs; the file still counts as the result,
    because the patch alone cannot know that byte. This pins the documented limit."""
    new = OLD[:1000] + bytes(500)
    patch = patch_parts(OLD, new, [Cover(0, 0, 1000)]).encode()
    assert _is_result(tmp_path, patch, bytes([new[0] ^ 1]) + new[1:])


def test_file_of_another_size_is_not_the_result(tmp_path: Path) -> None:
    """The new file with one byte more is not the result, because the patch names
    the exact size."""
    assert not _is_result(tmp_path, build_patch(OLD, MOVED), MOVED + b"x")


def test_patch_that_supplies_nothing_proves_nothing(tmp_path: Path) -> None:
    """A patch made of covers only is compared with its real result; the answer is
    no, because the file could just as well be the original."""
    patch = patch_parts(OLD, EDITED, [Cover(0, 0, len(OLD))]).encode()
    assert not _is_result(tmp_path, patch, EDITED)


def test_result_check_refuses_a_damaged_patch(tmp_path: Path) -> None:
    """The supplied bytes hold one more than the covers leave room for; the check
    fails instead of answering, because such a patch says nothing reliable."""
    parts = patch_parts(OLD, OLD[:1000] + bytes(500), [Cover(0, 0, 1000)])
    parts.supplied += b"x"
    with pytest.raises(PatchError):
        _is_result(tmp_path, parts.encode(), OLD[:1000] + bytes(500))
