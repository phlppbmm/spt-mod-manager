"""Stand-in DLLs that say which mod they belong to.

Only the plugin attribute every client mod carries is in them, laid out as
ECMA-335 demands of a custom attribute: a prolog, strings with their length in
front, and the number of named arguments.
"""

from blackbox.archives import library


def plugin_library(guid: str, name: str, version: str) -> bytes:
    """Return the DLL of a client plugin declaring ``guid``, ``name`` and ``version``."""
    strings = [text.encode() for text in (guid, name, version)]
    packed = b"".join(bytes([len(text)]) + text for text in strings)
    return library(f"{name} {version}") + b"\x01\x00" + packed + b"\x00\x00"
