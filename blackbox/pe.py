"""Minimal Windows executables carrying a version resource.

sptmod reads the SPT version from the server executable and the Escape from
Tarkov build from the client executable. Both are strings in the
``VS_VERSIONINFO`` resource of a PE image, so the synthetic game folders need
real images; these hold nothing but one resource section.
"""

import struct
from collections.abc import Mapping

_FILE_ALIGNMENT = 0x200
_SECTION_ADDRESS = 0x1000
_HEADERS_SIZE = 0x400
_DOS_HEADER_SIZE = 0x40
_OPTIONAL_HEADER_SIZE = 0xF0
_PE32_PLUS = 0x20B
_AMD64 = 0x8664
_VERSION_RESOURCE_TYPE = 16
_ENGLISH_US = 1033
_SUBDIRECTORY = 0x80000000
_DIRECTORY_SIZE = 24
_DATA_ENTRY_SIZE = 16


def build_executable(strings: Mapping[str, str]) -> bytes:
    """Return a PE32+ image whose version resource holds ``strings``.

    Keys are the names Windows shows, such as ``FileVersion`` and
    ``ProductVersion``; an empty mapping builds an image whose version cannot
    be read.
    """
    resources = _resource_section(_version_info(strings))
    padded = _aligned(resources, _FILE_ALIGNMENT)
    headers = _dos_header() + _coff_header() + _optional_header(len(resources)) + _section_header(
        len(resources), len(padded)
    )
    return headers.ljust(_HEADERS_SIZE, b"\0") + padded


def _aligned(data: bytes, boundary: int) -> bytes:
    return data + b"\0" * (-len(data) % boundary)


def _node(key: str, value: bytes = b"", value_length: int = 0, *, text: bool = True, children: bytes = b"") -> bytes:
    """Return one block of the version tree: header, key, value and child blocks."""
    prefix_size = struct.calcsize("<HHH")
    name = f"{key}\0".encode("utf-16-le")
    body = _aligned(b"\0" * prefix_size + name, 4)[prefix_size:]
    body += _aligned(value, 4) + children if children else value
    return struct.pack("<HHH", prefix_size + len(body), value_length, int(text)) + body


def _version_info(strings: Mapping[str, str]) -> bytes:
    entries = b"".join(
        _aligned(_node(key, f"{value}\0".encode("utf-16-le"), len(value) + 1), 4) for key, value in strings.items()
    )
    table = _node("040904B0", children=entries) if entries else _node("040904B0")
    fixed = struct.pack("<13I", 0xFEEF04BD, 0x10000, 0, 0, 0, 0, 0x3F, 0, 0x40004, 1, 0, 0, 0)
    return _node(
        "VS_VERSION_INFO", fixed, len(fixed), text=False, children=_node("StringFileInfo", children=table)
    )


def _resource_section(version_info: bytes) -> bytes:
    """Wrap ``version_info`` in the type, name and language levels of a resource tree."""

    def directory(identifier: int, target: int) -> bytes:
        return struct.pack("<IIHHHHII", 0, 0, 0, 0, 0, 1, identifier, target)

    data_offset = 3 * _DIRECTORY_SIZE + _DATA_ENTRY_SIZE
    return (
        directory(_VERSION_RESOURCE_TYPE, _SUBDIRECTORY | _DIRECTORY_SIZE)
        + directory(1, _SUBDIRECTORY | 2 * _DIRECTORY_SIZE)
        + directory(_ENGLISH_US, 3 * _DIRECTORY_SIZE)
        + struct.pack("<IIII", _SECTION_ADDRESS + data_offset, len(version_info), 0, 0)
        + version_info
    )


def _dos_header() -> bytes:
    return b"MZ".ljust(_DOS_HEADER_SIZE - 4, b"\0") + struct.pack("<I", _DOS_HEADER_SIZE)


def _coff_header() -> bytes:
    return b"PE\0\0" + struct.pack("<HHIIIHH", _AMD64, 1, 0, 0, 0, _OPTIONAL_HEADER_SIZE, 0x22)


def _optional_header(resources_size: int) -> bytes:
    """Return the PE32+ optional header; only the resource directory is filled in."""
    image_size = len(_aligned(b"\0" * (_SECTION_ADDRESS + resources_size), _SECTION_ADDRESS))
    header = bytearray(_OPTIONAL_HEADER_SIZE)
    struct.pack_into("<H", header, 0, _PE32_PLUS)
    struct.pack_into("<QII", header, 24, 0x140000000, _SECTION_ADDRESS, _FILE_ALIGNMENT)
    struct.pack_into("<II", header, 56, image_size, _HEADERS_SIZE)
    struct.pack_into("<I", header, 108, 16)
    struct.pack_into("<II", header, 112 + 2 * 8, _SECTION_ADDRESS, resources_size)
    return bytes(header)


def _section_header(size: int, raw_size: int) -> bytes:
    return struct.pack(
        "<8sIIIIIIHHI", b".rsrc", size, _SECTION_ADDRESS, raw_size, _HEADERS_SIZE, 0, 0, 0, 0, 0x40000040
    )
