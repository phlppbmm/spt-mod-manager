"""Published patches between two synthetic games, made as SPT makes them.

A file both games have in different states becomes an HDiffPatch delta, one
only the older game has comes complete, and one only the newer game has is
removed. Small ones share a bundle. Written to the published format; nothing
here comes from the program under test.
"""

import gzip
import hashlib
import io
import json
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass, field

from blackbox.archives import bulk, library
from blackbox.forge import FakeForge
from blackbox.live_game import BUNDLES, LiveGame

NEWER_BUILD = "41999"
CHANGED = f"{BUNDLES}/customs.bundle"
REWRITTEN = f"{BUNDLES}/shoreline.bundle"
BROUGHT = f"{BUNDLES}/woods.bundle"
REMOVED = f"{BUNDLES}/labyrinth.bundle"
_SMALL = 100_000


def make_newer(game: LiveGame) -> None:
    """Update ``game`` with a small change, a rewritten file, one more and one less."""
    changed = bytearray((game.root / CHANGED).read_bytes())
    changed[1000:1100] = bytes(100)
    size = (game.root / REWRITTEN).stat().st_size
    (game.root / BROUGHT).unlink()
    game.update(
        NEWER_BUILD,
        {CHANGED: bytes(changed), REWRITTEN: bulk(size, seed=55), REMOVED: library("labyrinth")},
    )


@dataclass
class GamePatch:
    """A patch from one build to another; scenarios damage it before it is published."""

    source_build: int
    target_build: int
    entries: list[dict[str, object]] = field(default_factory=list[dict[str, object]])
    blobs: list[bytes] = field(default_factory=list[bytes])

    def add(self, kind: str, blob: bytes, path: str | None = None) -> str:
        """Add an entry with a download and return the name of that download."""
        name = hashlib.sha256(blob).hexdigest()
        place = {} if path is None else {"Path": path}
        self.entries.append({**place, "Kind": kind, "Blob": name, "Size": len(blob)})
        self.blobs.append(blob)
        return name

    def publish(self, forge: FakeForge) -> str:
        """Publish the patch and return the path of its document on the server."""
        document = {
            "SourceClientVersion": self.source_build,
            "TargetClientVersion": self.target_build,
            "Entries": self.entries,
        }
        return forge.publish_patch(self.source_build, self.target_build, json.dumps(document).encode(), self.blobs)


def patch_between(newer: LiveGame, older: LiveGame) -> GamePatch:
    """Return the patch that turns ``newer`` back into ``older``."""
    before, after = newer.files(), older.files()
    patch = GamePatch(_build(before), _build(after))
    members: dict[str, bytes] = {}
    for path in sorted(before.keys() | after.keys()):
        if path not in after:
            patch.entries.append({"Path": path, "Kind": "del"})
        elif before.get(path) != after[path]:
            is_new = path not in before or path == "ConsistencyInfo"
            kind, content = ("new", after[path]) if is_new else ("delta", make_delta(before[path], after[path]))
            if len(content) < _SMALL:
                members[f"{path}.{kind}"] = content
            else:
                patch.add(kind, gzip.compress(content, 1) if is_new else content, path)
    patch.add("bundle", make_bundle(members))
    return patch


def make_bundle(members: Mapping[str, bytes]) -> bytes:
    """Return the zip file with ``members``."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, content in members.items():
            bundle.writestr(name, content)
    return buffer.getvalue()


def make_delta(old: bytes, new: bytes) -> bytes:
    """Return an HDiffPatch file: equal ends are taken from the old file, the middle is supplied."""
    limit = min(len(old), len(new))
    start = _equal(old[:limit], new[:limit])
    end = _equal(old[len(old) - limit + start :][::-1], new[len(new) - limit + start :][::-1])
    covers = b""
    count = 0
    if start:
        covers += _number(0) + _number(0) + _number(start)
        count += 1
    if end:
        # The second stretch follows the first one after what differs in between.
        gap_old, gap_new = len(old) - end - start, len(new) - end - start
        covers += _number(gap_old, tag_bits=1) + _number(gap_new) + _number(end)
        count += 1
    # One run says that nothing is added to the bytes of the old file.
    control = _number(len(new) - 1, tag_bits=2)
    supplied = new[start : len(new) - end]
    header = b"HDIFF13&zstd\0" + _number(len(new)) + _number(len(old)) + _number(count)
    for stream in (covers, control, b"", supplied):
        header += _number(len(stream)) + _number(0)
    return header + covers + control + supplied


def _equal(one: bytes, other: bytes) -> int:
    """Return how many bytes at the start are the same in both, which are equally long."""
    low, high = 0, len(one)
    while low < high:
        middle = (low + high + 1) // 2
        low, high = (middle, high) if one[:middle] == other[:middle] else (low, middle - 1)
    return low


def _number(value: int, tag_bits: int = 0) -> bytes:
    """Encode an integer in groups of 7 bits, highest first, behind ``tag_bits`` zero bits."""
    groups = [value & 0x7F]
    while value := value >> 7:
        groups.insert(0, value & 0x7F)
    if groups[0] >= 1 << (7 - tag_bits):
        groups.insert(0, 0)
    first = groups[0] | (0x80 >> tag_bits if len(groups) > 1 else 0)
    rest = [group | 0x80 for group in groups[1:-1]]
    return bytes([first, *rest, *groups[1:][-1:]])


def _build(files: Mapping[str, bytes]) -> int:
    version = json.loads(files["ConsistencyInfo"])["Version"]
    return int(str(version).rpartition(".")[2])
