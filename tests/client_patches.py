"""Builder of whole synthetic patches: the document, its blobs and the manifest entry between two clients.

What a patch holds is worked out from the two folders alone, as SPT does it: a
file both clients have in different states becomes a delta, one only the target
has is brought complete, one only the source has is removed. ``Logs`` and
``.bak`` files belong to no client and are left alone.
"""

import gzip
import hashlib
import io
import json
import zipfile
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from hdiff_builder import build_patch
from live_clients import HashStyle
from sptmod.core.installation.patches import Patch, PatchDocument, parse_document

type EntryJson = dict[str, str | int | list[str] | None]


@dataclass
class ClientPatch:
    """A patch before it is published; tests damage its parts and then publish it.

    Attributes:
        entries: The entries of the document.
        contents: The downloads by their name.
        members: The members of the one bundle by their name.
        chunk_size: The size of the pieces larger downloads get checksums for,
            0 for none.
    """

    source_build: int
    target_build: int
    folder: Path
    entries: list[EntryJson] = field(default_factory=list[EntryJson])
    contents: dict[str, bytes] = field(default_factory=dict[str, bytes])
    members: dict[str, bytes] = field(default_factory=dict[str, bytes])
    chunk_size: int = 0

    def store(self, content: bytes) -> EntryJson:
        """Keep ``content`` as a download and return the fields of an entry that name it."""
        blob = hashlib.sha256(content).hexdigest()
        self.contents[blob] = content
        return {"Blob": blob, "Size": len(content)}

    def add(self, kind: str, path: str, content: bytes) -> None:
        """Add an entry of its own; a new file is packed with gzip."""
        stored = gzip.compress(content, mtime=0) if kind == "new" else content
        self.entries.append({"Path": path, "Kind": kind, **self.store(stored)})

    def add_bundle(self, content: bytes) -> None:
        """Add ``content`` as a bundle."""
        self.entries.append({"Kind": "bundle", **self.store(content)})

    def document(self) -> bytes:
        """Return the document as it is published, with the members in a bundle."""
        if self.members:
            self.add_bundle(make_bundle(self.members))
            self.members = {}
        for entry in self.entries:
            content = self.contents.get(str(entry.get("Blob")), b"")
            if self.chunk_size and len(content) > self.chunk_size:
                starts = range(0, len(content), self.chunk_size)
                pieces = [content[start : start + self.chunk_size] for start in starts]
                hashes = [hashlib.sha256(piece).hexdigest() for piece in pieces]
                entry.update({"ChunkSize": self.chunk_size, "ChunkHashes": [*hashes]})
        return document_json(self.source_build, self.target_build, self.entries)

    def publish(self) -> PatchDocument:
        """Write the downloads into the folder and return the document as sptmod reads it."""
        raw = self.document()
        self.folder.mkdir(parents=True, exist_ok=True)
        for blob, content in self.contents.items():
            self.blob(blob).write_bytes(content)
        return parse_document(raw, patch_for(raw, self.source_build, self.target_build))

    def blob(self, name: str) -> Path:
        """Return the file a download lies in."""
        return self.folder / name


def make_bundle(members: Mapping[str, bytes]) -> bytes:
    """Return a zip file with ``members``."""
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, content in members.items():
            bundle.writestr(name, content)
    return target.getvalue()


def document_json(source_build: int, target_build: int, entries: object) -> bytes:
    """Return a patch document as it is published."""
    content = {"SourceClientVersion": source_build, "TargetClientVersion": target_build, "Entries": entries}
    return json.dumps(content).encode()


def patch_for(document: bytes, source_build: int, target_build: int) -> Patch:
    """Return the manifest entry of ``document``."""
    return Patch(source_build, target_build, hashlib.sha256(document).hexdigest(), ("https://a.example/p/doc.json",))


def client_contents(folder: Path) -> dict[str, bytes]:
    """Return the files of the client in ``folder`` without logs and backups."""
    files = {path.relative_to(folder).as_posix(): path for path in folder.rglob("*") if path.is_file()}
    return {
        name: path.read_bytes()
        for name, path in sorted(files.items())
        if not name.startswith("Logs/") and not name.endswith(".bak")
    }


def ship(folder: Path, files: Mapping[str, bytes], hashes: HashStyle = "checksum") -> None:
    """Add ``files`` to the client in ``folder`` and to its ``ConsistencyInfo``."""
    listed = folder / "ConsistencyInfo"
    content = json.loads(listed.read_bytes())
    for name, data in files.items():
        place = folder / name
        place.parent.mkdir(parents=True, exist_ok=True)
        place.write_bytes(data)
        proof: dict[str, str | int] = {"Checksum": (sum(data) + 2**31) % 2**32 - 2**31}
        if hashes == "md5":
            proof = {"Hash": hashlib.md5(data, usedforsecurity=False).hexdigest()}
        content["Entries"].append({"Path": name.replace("/", "\\"), "Size": len(data), **proof})
    listed.write_text(json.dumps(content), encoding="utf-8")


def make_client_patch(source: Path, target: Path, folder: Path, own_entries: Collection[str] = ()) -> ClientPatch:
    """Return the patch that turns the client ``source`` into the client ``target``.

    Everything goes into one bundle except the paths in ``own_entries``.
    """
    before, after = client_contents(source), client_contents(target)
    patch = ClientPatch(_build_of(before), _build_of(after), folder)
    for path in sorted(before.keys() | after.keys()):
        kind, content = "del", b""
        if path in after:
            is_new = path not in before or path == "ConsistencyInfo"
            kind, content = ("new", after[path]) if is_new else ("delta", b"")
        if path in before and path in after and kind == "delta":
            if before[path] == after[path]:
                continue
            content = build_patch(before[path], after[path])
        if path not in own_entries:
            patch.members[f"{path}.{kind}"] = content
        elif kind == "del":
            patch.entries.append({"Path": path, "Kind": kind})
        else:
            patch.add(kind, path, content)
    return patch


def _build_of(files: Mapping[str, bytes]) -> int:
    """Return the build the ``ConsistencyInfo`` of a client names."""
    return int(json.loads(files["ConsistencyInfo"])["Version"].rpartition(".")[2])
