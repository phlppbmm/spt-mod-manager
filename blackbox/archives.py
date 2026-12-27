"""Synthetic mods: what they consist of, how versions differ and how they ship.

A :class:`ModBuild` is one version of a mod. Its files are keyed by the paths
a published archive uses, ``SPT/user/mods/<folder>/...`` for the server part
and ``BepInEx/plugins/<folder>/...`` for the client part; ``installed`` maps
them to the folder names of one game layout. ``evolve`` derives the next
version, so a scenario states only what changes between two versions.
"""

import io
import json
import random
import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from blackbox.layouts import ARCHIVE_PREPATCHER_ROOT, ARCHIVE_SERVER_ROOT, PLUGINS_ROOT, Layout

_PROGRAM_MAGIC = (b"\x7fELF", b"#!")
_ARCHIVE_DATE = (2025, 6, 1, 12, 0, 0)


@dataclass(frozen=True)
class ModBuild:
    """One version of a synthetic mod.

    Attributes:
        name: The name sptmod lists the mod under: the ``package.json`` name of
            a mod with a server part, the DLL name of a client mod.
        version: The version of this build.
        folder: The folder name below the mod paths.
        payload: The files except ``package.json``, keyed by archive path.
        package: The fields of ``package.json`` besides name and version, or
            None when the mod ships no ``package.json``.
    """

    name: str
    version: str
    folder: str
    payload: Mapping[str, bytes]
    package: Mapping[str, object] | None = field(default=None)

    def server(self, relative: str) -> str:
        """Return the archive path of ``relative`` inside the server part."""
        return f"{ARCHIVE_SERVER_ROOT}/{self.folder}/{relative}"

    def client(self, relative: str) -> str:
        """Return the archive path of ``relative`` inside the client part."""
        return f"{PLUGINS_ROOT}/{self.folder}/{relative}"

    @property
    def files(self) -> dict[str, bytes]:
        """Every file of the mod, keyed by archive path."""
        if self.package is None:
            return dict(self.payload)
        document = {"name": self.name, "version": self.version, **self.package}
        content = json.dumps(document, indent=2, ensure_ascii=False).encode()
        return {self.server("package.json"): content, **self.payload}

    def installed(self, layout: Layout) -> dict[str, bytes]:
        """Return the files keyed by their path in a game folder of ``layout``."""
        return {
            layout.installed_path(path): content for path, content in self.files.items() if layout.installs(path)
        }

    def programs(self, layout: Layout) -> set[str]:
        """Return the installed paths Linux has to be able to run.

        Archives store no reliable executable bit, so an installed file has to
        be executable exactly when its content is an ELF image or a script
        naming its interpreter.
        """
        return {path for path, content in self.installed(layout).items() if content.startswith(_PROGRAM_MAGIC)}

    def with_prepatcher(self, guid: str, enums: bytes = b'[{"Enum": "Traders", "Name": "Acme"}]\n') -> "ModBuild":
        """Return this build with a server prepatcher for the mod GUID ``guid`` as well."""
        return replace(self, payload={**self.payload, f"{ARCHIVE_PREPATCHER_ROOT}/{guid}/enums.json": enums})

    def evolve(
        self, version: str, *, write: Mapping[str, bytes] | None = None, drop: Iterable[str] = ()
    ) -> "ModBuild":
        """Return the next version, with ``write`` added or replaced and ``drop`` gone.

        Both name archive paths, as :meth:`server` and :meth:`client` build them.

        Raises:
            KeyError: a path in ``drop`` is not part of this version.
        """
        payload = {**self.payload, **(write or {})}
        for path in drop:
            del payload[path]
        return replace(self, version=version, payload=payload)

    def archive(self) -> bytes:
        """Return the published archive, a zip file."""
        return zip_archive(self.files)

    def write_archive(self, directory: Path) -> Path:
        """Write the archive below ``directory`` as ``<folder>-<version>.zip``."""
        target = directory / f"{self.folder}-{self.version}.zip"
        target.write_bytes(self.archive())
        return target


def zip_archive(files: Mapping[str, bytes]) -> bytes:
    """Return a zip file holding ``files``, the same bytes on every call."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(zipfile.ZipInfo(path, _ARCHIVE_DATE), content, zipfile.ZIP_DEFLATED)
    return buffer.getvalue()


def library(label: str) -> bytes:
    """Return stand-in bytes for a DLL: binary, and different for every ``label``."""
    return b"MZ\x90\x00\x03\x00\r\n\x00" + label.encode() + b"\x00\xff\n"


def bulk(size: int, seed: int = 1) -> bytes:
    """Return ``size`` incompressible bytes, for downloads that take a while."""
    return random.Random(seed).randbytes(size)


def server_mod(
    name: str,
    version: str = "1.0.0",
    *,
    folder: str | None = None,
    files: Mapping[str, bytes] | None = None,
    dependencies: Mapping[str, str] | None = None,
) -> ModBuild:
    """Return a server mod with a library, a shipped config and a ``package.json``.

    Args:
        name: The mod name, also the folder unless ``folder`` is given.
        version: The version of the build.
        folder: The folder name below ``user/mods``.
        files: Further files, keyed by their path inside the mod folder.
        dependencies: The ``dependencies`` of the ``package.json``: mod name
            to version range.
    """
    place = folder or name
    root = f"{ARCHIVE_SERVER_ROOT}/{place}"
    payload = {
        f"{root}/{name}.Server.dll": library(f"{name} server {version}"),
        f"{root}/config/config.json": b'{\n  "enabled": true,\n  "multiplier": 1\n}\n',
        **{f"{root}/{path}": content for path, content in (files or {}).items()},
    }
    package = {"author": f"{name} author", "sptVersion": ">=4.0.0", "dependencies": dict(dependencies or {})}
    return ModBuild(name, version, place, payload, package)


def client_mod(
    name: str, version: str = "1.0.0", *, folder: str | None = None, files: Mapping[str, bytes] | None = None
) -> ModBuild:
    """Return a client mod: a folder with the DLL named ``name`` and no ``package.json``."""
    place = folder or name
    root = f"{PLUGINS_ROOT}/{place}"
    payload = {
        f"{root}/{name}.dll": library(f"{name} client {version}"),
        **{f"{root}/{path}": content for path, content in (files or {}).items()},
    }
    return ModBuild(name, version, place, payload)


def combined_mod(
    name: str,
    version: str = "1.0.0",
    *,
    server_files: Mapping[str, bytes] | None = None,
    client_files: Mapping[str, bytes] | None = None,
) -> ModBuild:
    """Return a mod with a server part and a client part."""
    server = server_mod(name, version, files=server_files)
    client = client_mod(name, version, files=client_files)
    return replace(server, payload={**server.payload, **client.payload})
