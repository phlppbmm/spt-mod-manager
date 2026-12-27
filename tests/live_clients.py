"""Builder of small synthetic live Escape from Tarkov folders.

A folder built here looks like the player's own game in everything a new
installation depends on: the executable names its version, ``ConsistencyInfo``
lists the shipped files with their true sizes and checksums, and next to them
lie the ``Logs`` folder and a ``.bak`` file no copy may contain. Like a real
``ConsistencyInfo`` it lists itself too, with a size it does not have.
"""

import hashlib
import json
from pathlib import Path
from typing import Literal

from pe_builder import build_synthetic_exe

LIVE_VERSION = "1.3.5.1.48982"

type HashStyle = Literal["checksum", "md5"]


def live_client_files(version: str = LIVE_VERSION) -> dict[str, bytes]:
    """Return the files the game ships in ``version``, by their path with ``/``.

    The executable and ``GameAssembly.dll`` differ between versions, everything
    else stays the same, as between two real updates.
    """
    release, _, build = version.rpartition(".")
    return {
        "EscapeFromTarkov.exe": build_synthetic_exe(f"{release}-{build}.36018", "ProductVersion"),
        "GameAssembly.dll": f"code of {version}".encode() * 40,
        "UnityPlayer.dll": b"\xff\x80engine" * 30,
        "EscapeFromTarkov_Data/globalgamemanagers": b"managers",
        "EscapeFromTarkov_Data/StreamingAssets/Windows/maps/factory.bundle": bytes(range(256)) * 8,
        "EscapeFromTarkov_Data/il2cpp_data/Metadata/global-metadata.dat": f"metadata of {version}".encode() * 20,
        "EscapeFromTarkov_Data/empty.resource": b"",
    }


def write_consistency(folder: Path, version: str = LIVE_VERSION, hashes: HashStyle = "checksum") -> Path:
    """Write the ``ConsistencyInfo`` that describes the shipped files in ``folder`` as they are now.

    ``hashes`` chooses the kind of proof: ``checksum`` as clients from 1.0 on
    carry it, ``md5`` as the clients before did.
    """
    entries: list[dict[str, str | int | bool]] = []
    for name in live_client_files(version):
        content = (folder / name).read_bytes()
        entry: dict[str, str | int | bool] = {"Path": name.replace("/", "\\"), "Size": len(content)}
        if hashes == "checksum":
            entry["Checksum"] = (sum(content) + 2**31) % 2**32 - 2**31
        else:
            entry["Hash"] = hashlib.md5(content, usedforsecurity=False).hexdigest()
        entries.append(entry | {"IsCritical": name.endswith(".exe")})
    entries.append({"Path": "ConsistencyInfo", "Size": 1, "Checksum": 1, "IsCritical": True})
    target = folder / "ConsistencyInfo"
    target.write_text(json.dumps({"Version": version, "Entries": entries}), encoding="utf-8")
    return target


def make_live_client(folder: Path, version: str = LIVE_VERSION, hashes: HashStyle = "checksum") -> Path:
    """Build a complete live client of ``version`` at ``folder`` and return the folder."""
    for name, content in live_client_files(version).items():
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    write_consistency(folder, version, hashes)
    (folder / "Logs/log_2026.12.27").mkdir(parents=True)
    (folder / "Logs/log_2026.12.27/application.log").write_text("a line of the log\n" * 20, encoding="utf-8")
    (folder / "EscapeFromTarkov_Data/globalgamemanagers.bak").write_bytes(b"left by an update")
    return folder
