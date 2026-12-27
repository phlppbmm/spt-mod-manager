"""The two game files SPT 5 patches before a start, and the patches it ships for them.

A patch is written in the simplest way the format of HDiffPatch allows: it
takes nothing from the original and supplies the whole result itself. The
contents are short, so every number in it is a single byte.
"""

from collections.abc import Mapping

ASSEMBLY = "GameAssembly.dll"
METADATA = "EscapeFromTarkov_Data/il2cpp_data/Metadata/global-metadata.dat"
ORIGINALS = {ASSEMBLY: b"code of the untouched game", METADATA: b"metadata of the untouched game"}
# What the official launcher of SPT 5 removes before a start, as far as the synthetic game has it.
CLEANED_UP = ("BattlEye", "ConsistencyInfo", "Logs")
_LONGEST_RUN = 32


def patched_files(version: str) -> dict[str, bytes]:
    """Return what SPT ``version`` makes of the originals; the first one keeps its size."""
    size = len(ORIGINALS[ASSEMBLY])
    return {
        ASSEMBLY: f"code for {version}".encode().ljust(size, b"."),
        METADATA: f"metadata of the game patched for {version}".encode(),
    }


def patch_files(runtime: str, version: str) -> dict[str, bytes]:
    """Return the patches SPT ``version`` ships, keyed by game-relative path."""
    folder = f"{runtime}/SPT_Data/Launcher/Patches/SPT-core"
    return {
        f"{folder}/{name}.delta": _patch(ORIGINALS[name], result) for name, result in patched_files(version).items()
    }


def backups(files: Mapping[str, bytes]) -> dict[str, bytes]:
    """Return ``files`` under the names the official launcher keeps originals by."""
    return {f"{name}.spt-bak": content for name, content in files.items()}


def _patch(original: bytes, result: bytes) -> bytes:
    """Return the patch from ``original`` to ``result``.

    The header names the kind, both sizes and the number of stretches taken
    from the original, then size and packed size of the four streams. Only two
    have content: the runs saying that nothing is added anywhere, and the
    supplied bytes.
    """
    full, rest = divmod(len(result), _LONGEST_RUN)
    runs = bytes([_LONGEST_RUN - 1] * full + ([rest - 1] if rest else []))
    sizes = [len(result), len(original), 0, 0, 0, len(runs), 0, 0, 0, len(result), 0]
    return b"HDIFF13&zstd\0" + bytes(sizes) + runs + result
