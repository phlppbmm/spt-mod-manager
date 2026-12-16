"""A Forge that behaves like the real one towards mods it only partly knows.

A plain import module, not a pytest plugin; the fixtures are in
:mod:`fixtures_links`. What matters about the real Forge here: every mod has a
GUID, the same one as its DLL declares, and a question about a version it never
published is not answered at all, instead of being refused.
"""

import zipfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import respx

from assembly_builder import client_dll, server_dll
from fixture_types import JsonDict
from forge_json import (
    current_version_json,
    mod_json_full,
    owner_json,
    page_envelope,
    recommended_version_json,
    success_envelope,
    updates_payload,
    version_json,
)
from game_sequences import MODS, PLUGINS, SPT_VERSION, Files, managed_files, write_files
from sptmod.core import services
from sptmod.core.forge.client import DEFAULT_BASE_URL, ForgeClient

FITS = "^4.0.0"
TOO_NEW = "^9.0.0"


@dataclass(frozen=True)
class Release:
    """One version a listed mod was published in."""

    version_id: int
    version: str
    spt: str
    link: str
    size: int


@dataclass
class Listing:
    """A mod on the Forge with its versions, oldest first.

    ``needs`` are the mods it depends on. ``is_held_back`` lets the Forge call
    every update of it blocked by another mod.
    """

    mod_id: int
    name: str
    guid: str | None
    author: str
    needs: list["Listing"] = field(default_factory=list["Listing"])
    releases: list[Release] = field(default_factory=list[Release])
    is_held_back: bool = False

    @property
    def slug(self) -> str:
        """The name as it appears in addresses."""
        return self.name.casefold().replace(" ", "-")


class LinkForge:
    """The Forge, its downloads and the cached mod list at ``db_path``.

    ``queries`` holds the mods and versions of every update question, in order.
    """

    def __init__(self, router: respx.MockRouter, client: ForgeClient, db_path: Path, work: Path) -> None:
        """Answer every endpoint from what has been listed and published so far."""
        self.client = client
        self.db_path = db_path
        self.queries: list[dict[str, str]] = []
        self._router = router
        self._work = work
        self._listings: dict[int, Listing] = {}
        router.get("/mods").mock(side_effect=self._answer_mods)
        router.get("/mods/updates").mock(side_effect=self._answer_updates)
        router.get("/mods/dependencies").mock(side_effect=self._answer_dependencies)

    def list_mod(
        self, mod_id: int, name: str, *, guid: str | None = None, author: str = "", needs: Sequence[Listing] = ()
    ) -> Listing:
        """List a mod nothing has been published of yet."""
        listing = Listing(mod_id, name, guid, author, list(needs))
        self._listings[mod_id] = listing

        def _versions(_: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=page_envelope([_version_json(release) for release in listing.releases]))

        self._router.get(f"/mod/{mod_id}/versions").mock(side_effect=_versions)
        return listing

    def publish(self, listing: Listing, version: str, files: Files | None = None, *, spt: str = FITS) -> respx.Route:
        """Publish ``files`` as the newest version and return the route of the download."""
        self._work.mkdir(parents=True, exist_ok=True)
        archive = self._work / f"{listing.slug}-{version}.zip"
        with zipfile.ZipFile(archive, "w") as target:
            for path, data in (files or {}).items():
                target.writestr(path, data)
        body = archive.read_bytes()
        link = f"https://dl.example/{listing.mod_id}/{archive.name}"
        version_id = listing.mod_id * 100 + len(listing.releases)
        listing.releases.append(Release(version_id, version, spt, link, len(body)))
        return self._router.get(link).mock(return_value=httpx.Response(200, content=body))

    def sync(self, root: Path) -> None:
        """Bring the cached mod list up to date with everything listed."""
        services.sync_catalog(root, full=True, db_path=self.db_path, client=self.client)

    def check(self, root: Path, *names: str) -> services.UpdatesReport:
        """Look for updates of ``names``, or of everything."""
        return services.check_updates(root, names or None, db_path=self.db_path, client=self.client)

    def update(self, root: Path, name: str, *, force: bool = False) -> services.UpdateResult:
        """Update the mod ``name``."""
        return services.update_mod(root, name, force=force, db_path=self.db_path, client=self.client)

    def install(self, root: Path, listing: Listing, *, force: bool = False) -> services.InstallModResult:
        """Install ``listing`` with what it needs."""
        return services.install_mod(root, listing.mod_id, force=force, db_path=self.db_path, client=self.client)

    def suggest(self, root: Path) -> services.LinkSuggestions:
        """Ask what the unlinked mods could be."""
        return services.suggest_links(root, db_path=self.db_path)

    def link(self, root: Path, name: str, listing: Listing) -> None:
        """Confirm that the mod ``name`` is ``listing``."""
        services.link_mods(root, [services.ModLink(name, listing.mod_id)], db_path=self.db_path)

    def _answer_mods(self, _: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=page_envelope([_mod_json(listing) for listing in self._listings.values()]))

    def _answer_updates(self, request: httpx.Request) -> httpx.Response:
        """Judge every version that was published and say nothing about the others."""
        asked = dict(pair.split(":", 1) for pair in request.url.params["mods"].split(","))
        self.queries.append(asked)
        answer = updates_payload(SPT_VERSION)
        for mod_id, version in asked.items():
            listing = self._listings.get(int(mod_id)) if mod_id.isdecimal() else None
            releases = listing.releases if listing else []
            release = next((known for known in releases if known.version == version), None)
            if listing and release:
                kind, entry = _verdict(listing, release)
                answer[kind].append(entry)
        return httpx.Response(200, json=success_envelope(answer))

    def _answer_dependencies(self, request: httpx.Request) -> httpx.Response:
        pair = request.url.params["mods"]
        listing = self._listings[int(pair.split(":", 1)[0])]
        return httpx.Response(200, json=success_envelope({pair: [_node(needed) for needed in listing.needs]}))


def _mod_json(listing: Listing) -> JsonDict:
    return mod_json_full(
        id=listing.mod_id,
        guid=listing.guid,
        name=listing.name,
        slug=listing.slug,
        owner=owner_json(id=listing.mod_id * 10, name=listing.author),
        detail_url=detail_url(listing),
        versions=[
            {
                "id": release.version_id,
                "version": release.version,
                "spt_version_constraint": release.spt,
                "downloads": 1,
                "published_at": "2025-01-02T00:00:00Z",
            }
            for release in listing.releases
        ],
    )


def detail_url(listing: Listing) -> str:
    """Return the address of the page of ``listing``."""
    return f"{DEFAULT_BASE_URL}/mods/{listing.slug}"


def _version_json(release: Release) -> JsonDict:
    return version_json(
        id=release.version_id,
        version=release.version,
        link=release.link,
        content_length=release.size,
        spt_version_constraint=release.spt,
        dependencies=[],
    )


def _verdict(listing: Listing, asked: Release) -> tuple[str, JsonDict]:
    """Return the list of the answer ``asked`` belongs in, and its entry there."""
    current = current_version_json(
        version_id=asked.version_id, mod_id=listing.mod_id, name=listing.name, version=asked.version
    )
    fitting = [release for release in listing.releases if release.spt == FITS]
    if not fitting:
        return "incompatible_with_spt", {**current, "reason": "too old", "latest_compatible_version": None}
    newest = fitting[-1]
    if newest.version == asked.version:
        return "up_to_date", {**current, "spt_versions": [SPT_VERSION]}
    if listing.is_held_back:
        latest = {"id": newest.version_id, "version": newest.version, "spt_versions": [SPT_VERSION]}
        return "blocked_updates", {
            "current_version": current,
            "latest_version": latest,
            "block_reason": "another mod needs it",
            "blocking_mods": [],
        }
    recommended = recommended_version_json(
        version_id=newest.version_id,
        version=newest.version,
        link=newest.link,
        content_length=newest.size,
        spt_version=SPT_VERSION,
    )
    return "updates", {"current_version": current, "recommended_version": recommended, "update_reason": "newer"}


def _node(listing: Listing) -> JsonDict:
    """Return ``listing`` as something another mod depends on."""
    newest = listing.releases[-1]
    return {
        "id": listing.mod_id,
        "guid": listing.guid,
        "name": listing.name,
        "slug": listing.slug,
        "latest_compatible_version": {
            "id": newest.version_id,
            "version": newest.version,
            "link": newest.link,
            "content_length": newest.size,
            "fika_compatibility": "unknown",
        },
        "conflict": False,
        "dependencies": [_node(needed) for needed in listing.needs],
    }


def plugin_files(folder: str, dll: bytes, **others: str) -> dict[str, str | bytes]:
    """Return a client mod: its DLL and further files, keyed by name without the suffix ``.txt``."""
    root = f"{PLUGINS}/{folder}"
    return {f"{root}/{folder}.dll": dll, **{f"{root}/{name}.txt": text for name, text in others.items()}}


def server_files(folder: str, dll: bytes, **others: str) -> dict[str, str | bytes]:
    """Return a server mod without ``package.json``, as SPT 4 mods are."""
    root = f"{MODS}/{folder}"
    return {f"{root}/{folder}.dll": dll, **{f"{root}/{name}.txt": text for name, text in others.items()}}


def adopt(root: Path, files: Files, name: str | None = None, version: str | None = None) -> str:
    """Put a mod there by hand, adopt it and return the name it is listed under."""
    write_files(root, files)
    first = next(iter(files))
    below = MODS if first.startswith(MODS) else PLUGINS
    target = Path(below, Path(first).relative_to(below).parts[0])
    return services.adopt_mod(root, target, name, version).mod.name


def links(root: Path) -> dict[str, str]:
    """Return the Forge ID of every active and disabled mod by its name."""
    return {
        mod.name: mod.forge_id for mod in services.list_mods(root, include_all=True) if str(mod.state) != "removed"
    }


def server_half(version: str) -> dict[str, str | bytes]:
    """Return the server part of ``version`` of the two-part mod Cool."""
    dll = server_dll(stored=["com.acme.cool"]) + version.encode()
    return server_files("Cool", dll, data=f"server {version}", config=f"server settings of {version}")


def client_half(version: str) -> dict[str, str | bytes]:
    """Return the client part of ``version`` of the two-part mod Cool."""
    dll = client_dll("com.acme.cool", "Cool", version)
    return plugin_files("Cool", dll, data=f"client {version}", config=f"client settings of {version}")


SERVER, CLIENT = "Cool", "Cool (client)"


def adopt_halves(
    root: Path, forge: LinkForge, server_version: str = "1.0.0", client_version: str = "1.0.0"
) -> Listing:
    """List the two-part mod with the versions 1.0.0 and 2.0.0 and adopt both halves, linking neither."""
    listing = forge.list_mod(7, "Cool", guid="com.acme.cool")
    for version in ("1.0.0", "2.0.0"):
        forge.publish(listing, version, {**server_half(version), **client_half(version)})
    forge.sync(root)
    adopt(root, server_half(server_version), version=server_version)
    adopt(root, client_half(client_version), version=client_version)
    return listing


def content(files: Files) -> dict[str, bytes]:
    """Return ``files`` as bytes, for comparing them with a folder."""
    return {path: text.encode() if isinstance(text, str) else text for path, text in files.items()}


def mod_content(root: Path) -> dict[str, bytes]:
    """Return every file below the mod folders."""
    return {
        path: entry[0] for path, entry in managed_files(root).items() if path.startswith((f"{MODS}/", f"{PLUGINS}/"))
    }
