"""A fake Forge and a fake SPT release source on one local server.

Usable without pytest::

    with FakeForge() as forge:
        mod = forge.publish_mod("Better Hideout")
        version = forge.publish_version(mod, "1.0.0", archive)
        download = forge.inject(version.file_path, Fault(hold_after=1000))

Mods, versions and SPT releases can be published at any time, also while a
client is connected. Every path can be made to misbehave through
:meth:`~blackbox.http_server.RecordingServer.inject`; a download does so under
its ``file_path``, an API call under :meth:`FakeForge.api_path`. Requests no
service is documented to answer are recorded, and
:meth:`~blackbox.http_server.RecordingServer.verify` fails on them.
"""

import hashlib
import json
import threading
from base64 import b64encode
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from math import ceil

from blackbox.forge_catalog import (
    Dependency,
    Document,
    PublishedBuild,
    PublishedMod,
    PublishedVersion,
    dependencies_document,
    mod_document,
    timestamp,
    updates_document,
    version_document,
)
from blackbox.http_server import RecordingServer, Reply, Request

_API_PREFIX = "/api/v0"
_RELEASES_PATH = "/spt/releases"
_MIRROR_PATH = "/spt/mirror"
_MAX_PER_PAGE = 50
_DEFAULT_PER_PAGE = 12
_FIRST_MOD_ID = 101
_FIRST_VERSION_ID = 9001
_PNG = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class PublishedRelease:
    """One SPT release on the fake release source.

    Attributes:
        version: The SPT version.
        client_build: The Escape from Tarkov build in the release title.
        archive: The bytes of the download.
        file_path: The path the bytes are served at, for injecting faults.
        published_at: When it was published.
        downloadable: Whether the release still offers its archive; most old
            SPT releases do not.
        mirror_paths: Where SPT's mirrors serve the bytes, in the order the
            manifest names them; empty when it does not name the release.
    """

    version: str
    client_build: str
    archive: bytes = field(repr=False)
    file_path: str
    published_at: datetime
    downloadable: bool = True
    mirror_paths: tuple[str, ...] = ()


class FakeForge(RecordingServer):
    """The Forge API, its downloads and thumbnails, and the SPT release list.

    Args:
        spt_versions: The SPT versions the Forge knows; asking about another
            one is a validation error, as on the real Forge.

    Attributes:
        mods: Everything published, in order.
        releases: The published SPT releases, in order.
    """

    def __init__(self, spt_versions: Sequence[str] = ("4.0.11", "4.0.12", "4.1.2", "4.1.3", "5.0.0", "5.0.1")) -> None:
        """Bind the port; the server answers inside a ``with`` block."""
        super().__init__(self._answer)
        self.mods: list[PublishedMod] = []
        self.releases: list[PublishedRelease] = []
        self._spt_versions = list(spt_versions)
        self._patches: list[Document] = []
        self._patch_files: dict[str, bytes] = {}
        self._publishing = threading.Lock()
        self._api: dict[str, Callable[[Request], Reply | None]] = {
            "/ping": lambda _: _success("pong"),
            "/mods": self._mods,
            "/mods/updates": self._updates,
            "/mods/dependencies": self._dependencies,
            "/spt/versions": lambda _: _success([{"version": version} for version in self._spt_versions]),
        }

    @property
    def api_url(self) -> str:
        """The base URL of the API, for ``SPTMOD_FORGE_URL``."""
        return f"{self.origin}{_API_PREFIX}"

    @property
    def releases_url(self) -> str:
        """The URL of the SPT release list, for ``SPTMOD_SPT_RELEASE_URL``."""
        return f"{self.origin}{_RELEASES_PATH}"

    @property
    def mirror_url(self) -> str:
        """The host with the mirror manifest, for ``SPTMOD_SPT_MIRROR_URL``."""
        return f"{self.origin}{_MIRROR_PATH}"

    @staticmethod
    def api_path(endpoint: str) -> str:
        """Return the server path of an API endpoint such as ``/mods/updates``."""
        return f"{_API_PREFIX}{endpoint}"

    def publish_mod(self, name: str, *, author: str = "Ada", thumbnail: bool = True) -> PublishedMod:
        """Publish a mod without any version yet."""
        with self._publishing:
            mod_id = _FIRST_MOD_ID + len(self.mods)
            mod = PublishedMod(
                mod_id=mod_id,
                name=name,
                guid=f"com.example.{name.casefold().replace(' ', '')}",
                author=author,
                thumbnail_url=f"{self.origin}/cdn/thumbnails/{mod_id}.png" if thumbnail else None,
                updated_at=datetime.now(UTC),
            )
            self.mods.append(mod)
        return mod

    def publish_version(
        self,
        mod: PublishedMod,
        version: str,
        archive: bytes,
        *,
        spt: str = ">=4.0.0",
        needs: Mapping[str, str] | None = None,
        announce_size: bool = True,
        older_builds: Mapping[str, bytes] | None = None,
    ) -> PublishedVersion:
        """Publish a version of ``mod`` and return it.

        Args:
            mod: The mod to publish for.
            version: The version number.
            archive: The bytes of the download.
            spt: The SPT versions it is for.
            needs: The dependencies: name of a published mod to the version
                constraint, such as ``{"Core Library": "^1.0.0"}``.
            announce_size: Whether the API names the size of the download; it
                does not for old versions on the real Forge.
            older_builds: Further files of this version for older SPT versions,
                keyed by those; ``archive`` and ``spt`` are the newest build.
        """
        by_name = {known.name: known for known in self.mods}
        dependencies = tuple(Dependency(by_name[name], constraint) for name, constraint in (needs or {}).items())
        with self._publishing:
            version_id = _FIRST_VERSION_ID + sum(len(known.versions) for known in self.mods)
            page = f"{self.origin}/mod/download/{mod.mod_id}/{mod.slug}/{version}"
            file_path = f"/cdn/mods/{version_id}/{mod.name.replace(' ', '-')}-{version}.zip"
            files = {spt: archive, **(older_builds or {})}
            builds = tuple(
                PublishedBuild(
                    build_id=version_id * 10 + len(files) - index,
                    spt=build_spt,
                    archive=content,
                    link=f"{page}/{version_id * 10 + len(files) - index}",
                    file_path=file_path if index == 0 else file_path.replace(".zip", f"-{index}.zip"),
                )
                for index, (build_spt, content) in enumerate(files.items())
            )
            entry = PublishedVersion(
                version_id=version_id,
                version=version,
                spt=" || ".join(files),
                archive=archive,
                link=builds[0].link if len(builds) > 1 else page,
                file_path=file_path,
                content_length=len(archive) if announce_size else None,
                dependencies=dependencies,
                published_at=datetime.now(UTC),
                builds=builds,
            )
            mod.versions.append(entry)
            mod.updated_at = entry.published_at
        return entry

    def publish_release(
        self,
        version: str,
        client_build: str,
        archive: bytes,
        *,
        downloadable: bool = True,
        mirrors: Sequence[str] = (),
    ) -> PublishedRelease:
        """Publish an SPT release; later ones count as newer.

        Args:
            version: The SPT version.
            client_build: The Escape from Tarkov build in the release title.
            archive: The bytes of the download.
            downloadable: Whether the release list offers the archive.
            mirrors: The names of the mirrors that have the archive.
        """
        with self._publishing:
            release = PublishedRelease(
                version=version,
                client_build=client_build,
                archive=archive,
                file_path=f"/cdn/spt/SPT-{version}-{client_build}.7z",
                published_at=datetime(2025, 6, 1 + len(self.releases), 12, tzinfo=UTC),
                downloadable=downloadable,
                mirror_paths=tuple(
                    f"{_MIRROR_PATH}/{name}/SPT-{version}-{client_build}-0a1b2c3.7z" for name in mirrors
                ),
            )
            self.releases.append(release)
        return release

    def publish_patch(self, source_build: int, target_build: int, document: bytes, blobs: Sequence[bytes]) -> str:
        """Publish what turns the game back from one build to another, and return the path of its document."""
        folder = f"{_MIRROR_PATH}/main/patches"
        path = f"{folder}/{source_build}_to_{target_build}.json"
        with self._publishing:
            self._patch_files[path] = document
            self._patch_files |= {f"{folder}/blobs/{hashlib.sha256(blob).hexdigest()}": blob for blob in blobs}
            self._patches.append(
                {
                    "SourceClientVersion": source_build,
                    "TargetClientVersion": target_build,
                    "Document": hashlib.sha256(document).hexdigest(),
                    "Mirrors": [{"Name": "Main", "Document": f"{self.origin}{path}"}],
                }
            )
        return path

    def _answer(self, request: Request) -> Reply | None:
        """Route one request; None means no service documents it."""
        with self._publishing:
            path = request.path
            if path.startswith(f"{_MIRROR_PATH}/"):
                return self._mirror(path)
            if request.method != "GET":
                return None
            if path == _RELEASES_PATH:
                return self._release_list(request)
            if path.startswith(f"{_API_PREFIX}/mod/"):
                return self._mod(request, path.removeprefix(f"{_API_PREFIX}/mod/").split("/"))
            if path.startswith(_API_PREFIX):
                handler = self._api.get(path.removeprefix(_API_PREFIX))
                return None if handler is None else handler(request)
            if path.startswith("/cdn/thumbnails/"):
                return self._thumbnail(request)
            return self._download(path)

    def _mods(self, request: Request) -> Reply | None:
        if not _only(request, "filter[updated_between]", "sort", "include", "page", "per_page"):
            return None
        mods = list(self.mods)
        between = request.query.get("filter[updated_between]")
        if between is not None:
            first, last = (date.fromisoformat(day) for day in between.split(","))
            mods = [mod for mod in mods if first <= mod.updated_at.date() <= last]
        if request.query.get("sort") == "-updated_at":
            mods.sort(key=lambda mod: mod.updated_at, reverse=True)
        elif "sort" in request.query:
            return None
        include = _names(request, "include")
        documents = [mod_document(mod, include, self._page_url(mod)) for mod in mods]
        return self._page(request, documents)

    def _mod(self, request: Request, parts: list[str]) -> Reply | None:
        mod = next((mod for mod in self.mods if str(mod.mod_id) == parts[0]), None)
        if parts[1:] == ["versions"] and _only(request, "page", "per_page"):
            if mod is None:
                return _error(404, "NOT_FOUND", "Resource not found.")
            return self._page(request, [version_document(entry) for entry in reversed(mod.versions)])
        if not parts[1:] and _only(request, "include"):
            if mod is None:
                return _error(404, "NOT_FOUND", "Resource not found.")
            return _success(mod_document(mod, _names(request, "include"), self._page_url(mod), detail=True))
        return None

    def _updates(self, request: Request) -> Reply | None:
        if not _only(request, "mods", "spt_version"):
            return None
        spt_version = request.query.get("spt_version", "")
        if spt_version not in self._spt_versions:
            return _error(400, "VALIDATION_FAILED", "The selected spt version is invalid.")
        installed = list(self._queried(request).values())
        return _success(updates_document(installed, spt_version, self._spt_versions))

    def _dependencies(self, request: Request) -> Reply | None:
        if not _only(request, "mods", "spt_version"):
            return None
        spt_version = request.query.get("spt_version", "")
        if spt_version not in self._spt_versions:
            return _error(400, "VALIDATION_FAILED", "The selected spt version is invalid.")
        wanted = {pair: entry for pair, (_, entry) in self._queried(request).items()}
        return _success(dependencies_document(wanted, spt_version))

    def _queried(self, request: Request) -> dict[str, tuple[PublishedMod, PublishedVersion]]:
        """Return the published versions behind the ``mods`` pairs, unknown ones left out."""
        found: dict[str, tuple[PublishedMod, PublishedVersion]] = {}
        for pair in _names(request, "mods"):
            identifier, _, version = pair.rpartition(":")
            for mod in self.mods:
                entry = mod.find(version)
                if identifier in (str(mod.mod_id), mod.guid) and entry is not None:
                    found[pair] = (mod, entry)
        return found

    def _page(self, request: Request, documents: list[Document]) -> Reply:
        """Return one page of ``documents`` in the paginated envelope."""
        page = int(request.query.get("page", "1"))
        size = min(int(request.query.get("per_page", str(_DEFAULT_PER_PAGE))), _MAX_PER_PAGE)
        last = max(1, ceil(len(documents) / size))
        start = (page - 1) * size
        shown = documents[start : start + size]
        address = f"{self.origin}{request.path}"

        def link(number: int) -> str:
            others = {name: value for name, value in request.query.items() if name != "page"}
            return f"{address}?" + "&".join(f"{name}={value}" for name, value in {**others, "page": number}.items())

        return _json_reply(
            200,
            {
                "success": True,
                "data": shown,
                "links": {
                    "first": link(1),
                    "last": link(last),
                    "prev": link(page - 1) if page > 1 else None,
                    "next": link(page + 1) if page < last else None,
                },
                "meta": {
                    "current_page": page,
                    "from": start + 1 if shown else None,
                    "last_page": last,
                    "path": address,
                    "per_page": size,
                    "to": start + len(shown) if shown else None,
                    "total": len(documents),
                },
            },
        )

    def _page_url(self, mod: PublishedMod) -> str:
        return f"{self.origin}/mod/{mod.mod_id}/{mod.slug}"

    def _release_list(self, request: Request) -> Reply | None:
        """Answer in the shape of the GitHub releases API."""
        if not _only(request, "per_page", "page"):
            return None
        return _json_reply(
            200,
            [
                {
                    "tag_name": release.version,
                    "name": f"SPT {release.version} ({release.client_build})",
                    "html_url": f"{self.origin}/spt/{release.version}",
                    "published_at": timestamp(release.published_at),
                    "draft": False,
                    "prerelease": False,
                    "assets": [
                        {
                            "name": release.file_path.rpartition("/")[2],
                            "browser_download_url": f"{self.origin}/spt/download/{release.version}",
                            "size": len(release.archive),
                        }
                    ]
                    if release.downloadable
                    else [],
                }
                for release in reversed(self.releases)
            ],
        )

    def _mirror(self, path: str) -> Reply | None:
        """Serve a manifest of SPT's mirrors, or a file on one of them."""
        if path == f"{_MIRROR_PATH}/release.json":
            return _json_reply(200, {"Releases": [self._manifest_entry(release) for release in self.releases]})
        if path == f"{_MIRROR_PATH}/mirrors.json":
            return _json_reply(200, {"Patches": list(self._patches)})
        archives = {mirror: release.archive for release in self.releases for mirror in release.mirror_paths}
        archives |= self._patch_files
        if path not in archives:
            return None
        return Reply(200, archives[path], {"Accept-Ranges": "bytes"}, ranged=True)

    def _manifest_entry(self, release: PublishedRelease) -> Document:
        """Describe a release as the manifest does: by its line, and with an MD5 only."""
        checksum = b64encode(hashlib.md5(release.archive, usedforsecurity=False).digest()).decode()
        return {
            "SPTVersion": release.version.rpartition(".")[0],
            "ClientVersion": release.client_build,
            "Mirrors": [
                {"Name": "Mirror", "DownloadUrl": f"{self.origin}{path}", "Hash": checksum}
                for path in release.mirror_paths
            ],
        }

    def _thumbnail(self, request: Request) -> Reply | None:
        """Serve a picture only to a request naming the Forge as its referrer."""
        path = request.path
        if not any(mod.thumbnail_url == f"{self.origin}{path}" for mod in self.mods):
            return None
        if request.headers.get("referer") != f"{self.origin}/":
            return Reply(403)
        return Reply(200, _PNG + path.encode(), {"Content-Type": "image/png"})

    def _download(self, path: str) -> Reply | None:
        """Redirect a download link to its file, or serve that file."""
        builds = [build for mod in self.mods for entry in mod.versions for build in entry.builds]
        files = {build.file_path: build.archive for build in builds}
        files |= {release.file_path: release.archive for release in self.releases}
        links = {entry.link: entry.file_path for mod in self.mods for entry in mod.versions}
        links |= {build.link: build.file_path for build in builds}
        links |= {f"{self.origin}/spt/download/{release.version}": release.file_path for release in self.releases}
        target = links.get(f"{self.origin}{path}")
        if target is not None:
            return Reply(307, headers={"Location": f"{self.origin}{target}"})
        if path not in files:
            return None
        headers = {
            "Content-Type": "application/octet-stream",
            "Accept-Ranges": "bytes",
            "Content-Disposition": f'attachment; filename="{path.rpartition("/")[2]}"',
        }
        return Reply(200, files[path], headers, ranged=True)


def _only(request: Request, *known: str) -> bool:
    """Return whether the request carries no parameter the fake does not implement."""
    return set(request.query) <= set(known)


def _names(request: Request, parameter: str) -> list[str]:
    return [name for name in request.query.get(parameter, "").split(",") if name]


def _json_reply(status: int, document: object) -> Reply:
    return Reply(status, json.dumps(document).encode(), {"Content-Type": "application/json"})


def _success(data: object) -> Reply:
    return _json_reply(200, {"success": True, "data": data})


def _error(status: int, code: str, message: str) -> Reply:
    return _json_reply(status, {"success": False, "code": code, "message": message})
