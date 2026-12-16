"""What a mod's DLL says about the mod: its identifier, name and version.

Only the bytes are searched, nothing is loaded or run. A client plugin carries
the ``[BepInPlugin]`` attribute; a server mod assigns or returns its identifier
as a literal in its code.
"""

import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

MAX_ASSEMBLY_BYTES: Final = 16 * 1024 * 1024
# No identifier is longer, counted in the bytes of its text.
_MAX_LITERAL_BYTES: Final = 512

_ATTRIBUTE_START: Final = re.compile(rb"\x01\x00(?=[\x01-\x7f])")
_ATTRIBUTE_STRINGS: Final = 3
_PLUGIN_VERSION: Final = re.compile(r"\d+\.")
# A string literal (ldstr) that is stored in a field (stfld) or returned (ret)
# right away. Identifiers of dependencies are passed on to something else.
_OWN_LITERAL: Final = re.compile(rb"\x72(...)\x70(?:\x7d...\x04|\x2a)", re.DOTALL)
# The first part holds a letter, otherwise it is a version.
_IDENTIFIER: Final = re.compile(r"(?=[^.]*[^\W\d_])[\w\-]+(?:\.[\w\-]+)+")
_METADATA_MAGIC: Final = b"BSJB"
_LITERALS_STREAM: Final = b"#US"


@dataclass(frozen=True)
class Plugin:
    """What a client plugin declares itself to be."""

    guid: str
    name: str
    version: str


@dataclass(frozen=True)
class Assembly:
    """What was found in a DLL, nothing when it could not be read.

    ``literals`` are the strings the code keeps or returns that have the form
    of an identifier; the one of a server mod is among them.
    """

    plugins: list[Plugin] = field(default_factory=list[Plugin])
    literals: set[str] = field(default_factory=set[str])


def read_assembly(file: Path) -> Assembly:
    """Return what the DLL ``file`` says about its mod, whatever state it is in.

    A file larger than :data:`MAX_ASSEMBLY_BYTES` is not looked into.
    """
    try:
        with file.open("rb") as stream:
            data = stream.read(MAX_ASSEMBLY_BYTES + 1)
    except OSError:
        return Assembly()
    if len(data) > MAX_ASSEMBLY_BYTES:
        return Assembly()
    return Assembly(plugins=_plugins(data), literals=_literals(data))


def _plugins(data: bytes) -> list[Plugin]:
    found: dict[Plugin, None] = {}
    for match in _ATTRIBUTE_START.finditer(data):
        texts = _short_strings(data, match.end())
        if len(texts) == _ATTRIBUTE_STRINGS and _PLUGIN_VERSION.match(texts[2]):
            found[Plugin(guid=texts[0], name=texts[1], version=texts[2])] = None
    return list(found)


def _short_strings(data: bytes, position: int) -> list[str]:
    """Return the length-prefixed strings at ``position``, up to the first that is none."""
    texts: list[str] = []
    while len(texts) < _ATTRIBUTE_STRINGS:
        length = int.from_bytes(data[position : position + 1])
        raw = data[position + 1 : position + 1 + length]
        text = raw.decode("utf-8", "replace").strip()
        if not text or length > 0x7F or len(raw) != length or not text.isprintable() or "�" in text:
            break
        texts.append(text)
        position += 1 + length
    return texts


def _literals(data: bytes) -> set[str]:
    try:
        heap = _literals_heap(data)
    except (struct.error, ValueError):
        return set()
    offsets = {int.from_bytes(match[1], "little") for match in _OWN_LITERAL.finditer(data)}
    texts = (_literal(heap, offset) for offset in offsets)
    return {text for text in texts if _IDENTIFIER.fullmatch(text)}


def _literals_heap(data: bytes) -> bytes:
    """Return the heap the string literals of the code are in.

    Raises:
        ValueError: ``data`` has no such heap.
        struct.error: the file ends too early.
    """
    root = data.index(_METADATA_MAGIC)
    (version_length,) = struct.unpack_from("<I", data, root + 12)
    position = root + 16 + version_length + 2
    (streams,) = struct.unpack_from("<H", data, position)
    position += 2
    for _ in range(streams):
        offset, size = struct.unpack_from("<II", data, position)
        name = data[position + 8 : data.index(b"\0", position + 8)]
        if name == _LITERALS_STREAM:
            return data[root + offset : root + offset + size]
        position += 8 + (len(name) // 4 + 1) * 4
    raise ValueError("the file has no string literals")


def _literal(heap: bytes, offset: int) -> str:
    """Return the literal at ``offset``, empty when there is none or it is too long for an identifier."""
    first, second = int.from_bytes(heap[offset : offset + 1]), int.from_bytes(heap[offset + 1 : offset + 2])
    if first < 0x80:
        start, length = offset + 1, first
    elif first < 0xC0:
        start, length = offset + 2, (first & 0x3F) << 8 | second
    else:
        return ""
    if length > _MAX_LITERAL_BYTES:
        return ""
    # The last byte is a flag and no text.
    return heap[start : start + max(length - 1, 0)].decode("utf-16-le", "replace")
