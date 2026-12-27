"""Synthetic .NET assemblies holding what tells which mod a DLL belongs to.

A plain import module, not a pytest plugin. The bytes follow ECMA-335: custom
attribute values are a prolog and length-prefixed strings, string literals are
kept in the ``#US`` stream of the metadata, and the code refers to them by
token. Nothing here can be loaded; only what sptmod looks at is there.
"""

import struct
from collections.abc import Sequence

from pe_builder import build_synthetic_exe, pad4

_PROLOG = b"\x01\x00"
_NO_NAMED_ARGUMENTS = b"\x00\x00"
_LDARG_0, _LDSTR, _CALL, _STFLD, _RET = b"\x02", b"\x72", b"\x28", b"\x7d", b"\x2a"
_LDC_0, _NEWOBJ = b"\x16", b"\x73"
_LITERAL_TABLE, _FIELD_TABLE, _MEMBER_TABLE = b"\x70", b"\x04", b"\x0a"


def attribute(*arguments: str, flags: bytes = b"") -> bytes:
    """Return the value of a custom attribute constructed with the strings ``arguments``."""
    strings = [argument.encode() for argument in arguments]
    packed = b"".join(bytes([len(string)]) + string for string in strings)
    return _PROLOG + packed + flags + _NO_NAMED_ARGUMENTS


def client_dll(guid: str, name: str = "Plugin", version: str = "1.0.0", *, file_version: str = "") -> bytes:
    """Return a client plugin declaring ``guid``, ``name`` and ``version``.

    Around the plugin attribute are others every real plugin has, among them
    the one naming a plugin it depends on. ``file_version`` is what the version
    resource of the file says, which is often something else.
    """
    image = build_synthetic_exe(file_version) if file_version else b"MZ\x90\x00"
    return b"".join(
        [
            image,
            attribute(".NETFramework,Version=v4.7.2"),
            attribute("com.needed.library", flags=b"\x01\x00\x00\x00"),
            attribute(guid, name, version),
            attribute("Copyright 2025"),
        ]
    )


def server_dll(*, stored: Sequence[str] = (), returned: Sequence[str] = (), passed_on: Sequence[str] = ()) -> bytes:
    """Return a server mod whose code uses string literals in three ways.

    ``stored`` ones are assigned to a field, ``returned`` ones are the result
    of a getter, and ``passed_on`` ones are handed to a method, the way a mod
    asks whether another one is installed.
    """
    heap = bytearray(b"\x00")
    code = bytearray()
    for literals, use in (
        (passed_on, _CALL + b"\x05\x00\x00" + _MEMBER_TABLE),
        (stored, _STFLD + b"\x07\x00\x00" + _FIELD_TABLE),
        (returned, _RET),
    ):
        for literal in literals:
            code += _LDARG_0 + _LDSTR + struct.pack("<I", len(heap))[:3] + _LITERAL_TABLE + use
            heap += _user_string(literal)
    return b"MZ\x90\x00" + bytes(code) + _metadata({"#~": b"\x00" * 8, "#US": bytes(heap)})


def ranged_dll(spt_range: str, *, version: str = "2.3.0", field: str = "SptVersion", is_large: bool = False) -> bytes:
    """Return a server mod whose metadata declares ``version`` and, in the property ``field``, ``spt_range``.

    Both are objects made of a literal, so only the names of the fields tell
    them apart. ``is_large`` gives it so many types, fields and names that the
    tables refer to each other with four bytes instead of two.
    """
    filler = 70_000 if is_large else 1
    index = struct.Struct("<I" if is_large else "<H")
    names = b"\x00" + b"".join(f"<{name}>k__BackingField\0".encode() for name in ("Version", field))
    name_offsets = (*[0] * filler, 1, 1 + names.index(b"\0", 1))
    rows = {
        0x00: [b"\x00\x00" + index.pack(0) * 4],
        0x01: [index.pack(0) * 3] * filler,
        0x02: [b"\x00" * 4 + index.pack(0) * 4 + b"\x01\x00"],  # there is no table of methods
        0x04: [b"\x00\x00" + index.pack(offset) + index.pack(0) for offset in name_offsets],
    }
    tables = struct.pack("<IBBBBQQ", 0, 2, 0, 7 if is_large else 0, 1, sum(1 << table for table in rows), 0)
    tables += struct.pack(f"<{len(rows)}I", *map(len, rows.values()))
    tables += b"".join(row for table in rows.values() for row in table)
    heap, code = b"\x00", b""
    for literal, row in ((version, filler + 1), (spt_range, filler + 2)):
        code += _LDARG_0 + _LDSTR + struct.pack("<I", len(heap))[:3] + _LITERAL_TABLE + _LDC_0
        code += _NEWOBJ + b"\x05\x00\x00" + _MEMBER_TABLE + _STFLD + struct.pack("<I", row)[:3] + _FIELD_TABLE
        heap += _user_string(literal)
    return b"MZ\x90\x00" + code + _metadata({"#~": tables, "#Strings": names, "#US": heap})


def _user_string(text: str) -> bytes:
    """Return ``text`` as an entry of the ``#US`` stream, its length compressed."""
    content = text.encode("utf-16-le") + b"\x00"
    length = len(content)
    if length < 0x80:
        return bytes([length]) + content
    return struct.pack(">H", 0x8000 | length) + content


def _metadata(streams: dict[str, bytes]) -> bytes:
    """Return the metadata root with ``streams`` behind it."""
    version = pad4(b"v4.0.30319\0")
    start = b"BSJB" + struct.pack("<HHII", 1, 1, 0, len(version)) + version + struct.pack("<HH", 0, len(streams))
    names = {name: pad4(name.encode() + b"\0") for name in streams}
    position = len(start) + sum(8 + len(name) for name in names.values())
    headers, contents = b"", b""
    for name, content in streams.items():
        headers += struct.pack("<II", position + len(contents), len(content)) + names[name]
        contents += pad4(content)
    return start + headers + contents
