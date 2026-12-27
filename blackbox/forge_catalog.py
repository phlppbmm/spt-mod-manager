"""What the fake Forge has published, and the documents its API answers with.

Follows ``docs/FORGE_API.md``. A constraint or version the small matcher below
does not understand raises, so a scenario never runs on a silent misreading.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from blackbox.errors import HarnessError

type Document = dict[str, object]

_EMBEDDED_VERSIONS = 6


@dataclass(frozen=True)
class Dependency:
    """A published version needing ``mod`` in a version matching ``constraint``."""

    mod: "PublishedMod"
    constraint: str


@dataclass(frozen=True)
class PublishedBuild:
    """One file of a version, for the SPT versions ``spt``; ``link`` redirects to ``file_path``."""

    build_id: int
    spt: str
    archive: bytes = field(repr=False)
    link: str
    file_path: str


@dataclass(frozen=True)
class PublishedVersion:
    """One downloadable version of a mod on the fake Forge.

    With several builds the version itself leads to the file for the newest SPT.

    Attributes:
        version_id: The Forge ID of the version.
        version: The version number.
        spt: The SPT versions it is for, such as ``~4.1.0``.
        archive: The bytes of the download.
        link: The download link the API hands out; it redirects to the file.
        file_path: The path the bytes are served at, which is what faults of
            the download are injected on.
        content_length: The size the API announces, None when it knows none.
        dependencies: The mods it needs.
        published_at: When it was published.
        builds: Its files, the one for the newest SPT first.
    """

    version_id: int
    version: str
    spt: str
    archive: bytes = field(repr=False)
    link: str
    file_path: str
    content_length: int | None
    dependencies: tuple[Dependency, ...]
    published_at: datetime
    builds: tuple[PublishedBuild, ...]


@dataclass
class PublishedMod:
    """One mod on the fake Forge with its versions, oldest first."""

    mod_id: int
    name: str
    guid: str
    author: str
    thumbnail_url: str | None
    updated_at: datetime
    versions: list[PublishedVersion] = field(default_factory=list[PublishedVersion])

    @property
    def slug(self) -> str:
        """The name as it appears in addresses."""
        return self.name.casefold().replace(" ", "-")

    def newest(self, spt_version: str, constraints: Iterable[str] = ()) -> PublishedVersion | None:
        """Return the newest version for ``spt_version`` matching all ``constraints``."""
        wanted = list(constraints)
        fitting = [
            entry
            for entry in self.versions
            if matches(spt_version, entry.spt) and all(matches(entry.version, constraint) for constraint in wanted)
        ]
        return max(fitting, key=lambda entry: version_numbers(entry.version), default=None)

    def find(self, version: str) -> PublishedVersion | None:
        """Return the published version with that number."""
        return next((entry for entry in self.versions if entry.version == version), None)


def version_numbers(version: str) -> tuple[int, int, int]:
    """Return the three numbers of ``version``, missing ones as zero.

    Raises:
        HarnessError: ``version`` is not dotted numbers.
    """
    chunks = version.split(".")
    if len(chunks) > 3 or not all(chunk.isdigit() for chunk in chunks):
        raise HarnessError(f"the fake Forge does not understand the version {version!r}")
    major, minor, patch = [*map(int, chunks), 0, 0][:3]
    return major, minor, patch


def matches(version: str, constraint: str) -> bool:
    """Return whether ``version`` satisfies every blank-separated part of a ``||`` alternative of ``constraint``."""
    return any(
        all(_matches_part(version_numbers(version), part) for part in alternative.split())
        for alternative in constraint.split("||")
    )


def _matches_part(version: tuple[int, int, int], part: str) -> bool:
    operator = part.rstrip("0123456789.")
    bound = version_numbers(part.removeprefix(operator))
    major, minor, patch = bound
    if operator == "^":
        upper = (major + 1, 0, 0) if major else (0, minor + 1, 0) if minor else (0, 0, patch + 1)
        return bound <= version < upper
    if operator == "~":
        return bound <= version < (major, minor + 1, 0)
    results = {
        "": version == bound,
        "=": version == bound,
        ">=": version >= bound,
        "<=": version <= bound,
        ">": version > bound,
        "<": version < bound,
    }
    if operator not in results:
        raise HarnessError(f"the fake Forge does not understand the constraint {part!r}")
    return results[operator]


def timestamp(moment: datetime) -> str:
    """Return ``moment`` the way the Forge writes times."""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def mod_document(mod: PublishedMod, include: Sequence[str], page_url: str, *, detail: bool = False) -> Document:
    """Return the mod object of ``/mods`` or, with ``detail``, of ``/mod/{id}``."""
    document: Document = {
        "id": mod.mod_id,
        "hub_id": None,
        "guid": mod.guid,
        "name": mod.name,
        "slug": mod.slug,
        "teaser": f"What {mod.name} does.",
        "thumbnail": mod.thumbnail_url,
        "downloads": 1000 + mod.mod_id,
        "favourites_count": 12,
        "endorsements_count": 3,
        "category_id": 5,
        "cheat_notice": None,
        "owner": {"id": 10, "name": mod.author, "profile_photo_url": None, "cover_photo_url": None},
        "additional_authors": [],
        "detail_url": page_url,
        "fika_compatibility": True,
        "featured": False,
        "contains_ads": False,
        "contains_ai_content": False,
        "shows_profile_binding_notice": False,
        "published_at": timestamp(mod.updated_at),
        "created_at": timestamp(mod.updated_at),
        "updated_at": timestamp(mod.updated_at),
    }
    if detail:
        document |= {"description": f"<p>All about {mod.name}.</p>", "custom_ai_disclosure": None}
    optional: Document = {
        "versions": [_version_summary(entry) for entry in reversed(mod.versions[-_EMBEDDED_VERSIONS:])],
        "license": {"id": 1, "name": "MIT License", "link": "https://license.invalid/mit"},
        "category": {"id": 5, "hub_id": None, "title": "Gameplay", "slug": "gameplay", "description": None},
        "source_code_links": [{"url": f"https://code.invalid/{mod.slug}", "label": "Source"}],
    }
    return document | {name: optional[name] for name in include}


def _version_summary(entry: PublishedVersion) -> Document:
    return {
        "id": entry.version_id,
        "version": entry.version,
        "spt_version_constraint": entry.spt,
        "downloads": 7,
        "published_at": timestamp(entry.published_at),
        "builds": [
            {
                "id": build.build_id,
                "link": build.link,
                "content_length": None if entry.content_length is None else len(build.archive),
                "spt_version_constraint": build.spt,
                "verification_status": "verified",
            }
            for build in entry.builds
        ],
    }


def version_document(entry: PublishedVersion) -> Document:
    """Return the version object of ``/mod/{id}/versions``."""
    return _version_summary(entry) | {
        "hub_id": None,
        "description": f"Notes of {entry.version}.",
        "link": entry.link,
        "content_length": entry.content_length,
        "fika_compatibility": "compatible",
        "created_at": timestamp(entry.published_at),
        "updated_at": timestamp(entry.published_at),
    }


def updates_document(
    installed: Sequence[tuple[PublishedMod, PublishedVersion]], spt_version: str, spt_versions: Sequence[str]
) -> Document:
    """Return the ``data`` of ``/mods/updates`` for the ``installed`` versions."""
    updates: list[Document] = []
    blocked: list[Document] = []
    current: list[Document] = []
    incompatible: list[Document] = []
    for mod, entry in installed:
        identity: Document = {"id": entry.version_id, "mod_id": mod.mod_id, "guid": mod.guid, "name": mod.name}
        identity["version"] = entry.version
        newest = mod.newest(spt_version)
        if newest is None:
            reason = {"reason": "no_compatible_version", "latest_compatible_version": None}
            incompatible.append(identity | reason)
        elif version_numbers(newest.version) <= version_numbers(entry.version):
            current.append(identity | {"spt_versions": _published_for(entry, spt_versions)})
        elif blockers := _blockers(mod, newest, installed):
            latest: Document = {"id": newest.version_id, "version": newest.version}
            latest["spt_versions"] = _published_for(newest, spt_versions)
            blocked.append(
                {
                    "current_version": identity | {"slug": mod.slug},
                    "latest_version": latest,
                    "block_reason": "dependency_constraint_violation",
                    "blocking_mods": blockers,
                }
            )
        else:
            recommended = _download_document(newest) | _build_download(newest, spt_version)
            recommended |= {"spt_versions": _published_for(newest, spt_versions)}
            updates.append(
                {
                    "current_version": identity | {"slug": mod.slug},
                    "recommended_version": recommended,
                    "update_reason": "newer_version_available",
                }
            )
    return {
        "spt_version": spt_version,
        "updates": updates,
        "blocked_updates": blocked,
        "up_to_date": current,
        "incompatible_with_spt": incompatible,
    }


def _blockers(
    mod: PublishedMod, newest: PublishedVersion, installed: Sequence[tuple[PublishedMod, PublishedVersion]]
) -> list[Document]:
    """Return the installed mods whose dependency on ``mod`` rules ``newest`` out."""
    return [
        {
            "mod_id": other.mod_id,
            "mod_guid": other.guid,
            "mod_name": other.name,
            "current_version": entry.version,
            "constraint": need.constraint,
            "incompatible_with": newest.version,
        }
        for other, entry in installed
        for need in entry.dependencies
        if need.mod is mod and not matches(newest.version, need.constraint)
    ]


def _published_for(entry: PublishedVersion, spt_versions: Sequence[str]) -> list[str]:
    return [version for version in spt_versions if matches(version, entry.spt)]


def _download_document(entry: PublishedVersion) -> Document:
    return {
        "id": entry.version_id,
        "version": entry.version,
        "link": entry.link,
        "content_length": entry.content_length,
        "fika_compatibility": "compatible",
    }


def _build_download(entry: PublishedVersion, spt_version: str) -> Document:
    """Return the link and size of the build for ``spt_version``, nothing where there is no choice."""
    if len(entry.builds) == 1:
        return {}
    build = next(build for build in entry.builds if matches(spt_version, build.spt))
    return {"link": build.link, "content_length": len(build.archive)}


def dependencies_document(
    wanted: Mapping[str, PublishedVersion], spt_version: str
) -> dict[str, list[Document]]:
    """Return the ``data`` of ``/mods/dependencies``, keyed by the queried pairs."""
    constraints: dict[int, list[str]] = {}
    for entry in wanted.values():
        _collect_constraints(entry, spt_version, constraints)
    return {
        pair: [_dependency_node(need.mod, spt_version, constraints) for need in entry.dependencies]
        for pair, entry in wanted.items()
    }


def _collect_constraints(entry: PublishedVersion, spt_version: str, found: dict[int, list[str]]) -> None:
    for need in entry.dependencies:
        known = found.setdefault(need.mod.mod_id, [])
        if need.constraint in known:
            continue
        known.append(need.constraint)
        chosen = need.mod.newest(spt_version, known)
        if chosen is not None:
            _collect_constraints(chosen, spt_version, found)


def _dependency_node(mod: PublishedMod, spt_version: str, constraints: Mapping[int, Sequence[str]]) -> Document:
    chosen = mod.newest(spt_version, constraints[mod.mod_id])
    return {
        "id": mod.mod_id,
        "guid": mod.guid,
        "name": mod.name,
        "slug": mod.slug,
        "latest_compatible_version": None if chosen is None else _download_document(chosen),
        "conflict": chosen is None and mod.newest(spt_version) is not None,
        "dependencies": []
        if chosen is None
        else [_dependency_node(need.mod, spt_version, constraints) for need in chosen.dependencies],
    }
