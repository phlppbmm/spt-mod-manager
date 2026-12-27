"""Moving a player from an older SPT installation into a new one.

The old installation is only read. Its profiles are copied, and its mods are
installed anew from the Forge in the version for the new SPT, because no file
of a mod works in both. What was active there is remembered outside both
folders, so mods that have no version yet can be moved later.
"""

import hashlib
import json
import os
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Final, Literal

from sptmod.core import old_settings
from sptmod.core.change import Step, apply_change, has_lost_head, interrupted
from sptmod.core.errors import (
    CatalogUnavailableError,
    DirtyTreeError,
    ForgeUnavailableError,
    GameRunningError,
    GitError,
    GitMissingError,
    InstallationTargetError,
    InvalidPathError,
    ModFileWriteError,
    NotAGameDirError,
    OperationInProgressError,
    PartialInstallError,
    SptmodError,
)
from sptmod.core.forge.catalog import NoCompatibleVersionError
from sptmod.core.forge.client import ForgeClient
from sptmod.core.forge.resolve import plan_install
from sptmod.core.game_dir import GameLayout, detect_layout, ensure_game_not_running, resolve_spt_version
from sptmod.core.installation.copying import refuse_overlap
from sptmod.core.models import ACTIVE_STATES, Json, ModInfo, ModState, ProfileSummary, Progress
from sptmod.core.moves import RecordedMod, RecordedMove, default_moves_path, load_move, save_move
from sptmod.core.ownership import SNAPSHOT_PREFIX
from sptmod.core.profile import profile_summaries
from sptmod.core.profile.files import UNREADABLE_PROFILE
from sptmod.core.records import MODE_FILE, TreeEntry
from sptmod.core.repo import Repo
from sptmod.core.services.common import InstallStep, open_catalog, required_spt_version
from sptmod.core.services.install_forge import install_mod
from sptmod.core.services.links import LinkCandidate, suggest_links
from sptmod.core.services.profiles import back_up_profiles, drop_backups
from sptmod.core.services.spt import CATALOG_MISSING_NOTICE, CATALOG_UNREADABLE_NOTICE
from sptmod.core.services.state import ensure_installable, list_mods
from sptmod.core.sptrelease.apply import compare_versions, version_key
from sptmod.core.workspace import game_lock, refuse_unfinished

type MoveProfileState = Literal["ready", "there", "same", "unreadable"]
type MoveModState = Literal["ready", "installed", "waiting", "blocked", "unlinked"]

# The oldest SPT whose profiles are known to keep the content of missing mods.
_PROVEN_SINCE: Final = "4.1.7"
_PROFILE_ID: Final = re.compile(r"[0-9a-fA-F]{24}")
_LEADING_VERSION: Final = re.compile(r"\s*(\d+(?:\.\d+)*)")

_NO_PROFILE_ID: Final = "The server only loads profiles whose file name is a profile ID."
_OTHER_CONTENT: Final = "The new installation has this profile already, with other content."
_CHANGED_SINCE: Final = "This profile was moved before, and the one in the new installation has changed since."
_NOT_LINKED: Final = "It is not linked to the Forge, so sptmod does not know which mod to install."
_FORGE_OUT_OF_REACH: Final = (
    "The Forge cannot be reached right now, so it was not checked whether everything the mods need is available."
)

# What says that nothing can be done in the folder, whichever mod comes next.
_FOLDER_ERRORS: Final = (
    DirtyTreeError,
    GameRunningError,
    GitError,
    GitMissingError,
    NotAGameDirError,
    OperationInProgressError,
)


@dataclass(frozen=True)
class MoveProfile:
    """A player profile of the old installation and what moving it would do.

    ``state`` is ``ready``, ``same`` when the new installation has exactly this
    profile, ``there`` when it has one of that ID with other content, or
    ``unreadable``; ``reason`` explains the last two. ``unproven`` is set when
    the profile was last used before SPT 4.1.7, or nobody knows when.
    ``changed_since_move`` is set when the one in the new installation is not
    what an earlier move replaced: the player may have played it.
    """

    file: str
    profile_id: str
    nickname: str
    level: int
    side: str
    state: MoveProfileState
    reason: str = ""
    unproven: bool = False
    changed_since_move: bool = False


@dataclass(frozen=True)
class MoveMod:
    """A mod of the old installation and what moving it would do.

    ``names`` holds several names for the parts of one mod. ``state`` is

    * ``ready``: ``new_version`` can be installed;
    * ``installed``: the new installation has the mod;
    * ``waiting``: there is no version for the new SPT yet;
    * ``blocked``: there is one, but ``reason`` keeps it from being installed;
    * ``unlinked``: nobody said which mod of the Forge it is; ``candidates``
      are the likely ones with a version for the new SPT.

    ``settings`` are the settings files the player changed, relative to the
    old installation.
    """

    names: list[str]
    forge_id: int | None
    version: str
    enabled: bool
    state: MoveModState
    new_version: str = ""
    reason: str = ""
    candidates: list[LinkCandidate] = field(default_factory=list[LinkCandidate])
    settings: list[Path] = field(default_factory=list[Path])


@dataclass(frozen=True)
class MovePlan:
    """What can be moved from an old installation into a new one.

    ``notes`` are sentences to show before the player starts. While ``checked``
    is false, ``notice`` says what about the mods could not be found out.
    """

    source: Path
    source_version: str
    spt_version: str
    profiles: list[MoveProfile] = field(default_factory=list[MoveProfile])
    mods: list[MoveMod] = field(default_factory=list[MoveMod])
    notes: list[str] = field(default_factory=list[str])
    checked: bool = True
    notice: str = ""


@dataclass(frozen=True)
class MovedMod:
    """A mod that was asked for and is in the new installation."""

    name: str
    forge_id: int
    version: str


@dataclass(frozen=True)
class MoveFailure:
    """A mod that was asked for and could not be installed."""

    name: str
    forge_id: int
    reason: str


@dataclass(frozen=True)
class MoveResult:
    """Outcome of :func:`apply_move`.

    ``profiles`` and ``mods`` are what was asked for and is in the new
    installation now, from this call or an earlier one. ``profiles_kept`` are
    the IDs left alone because the new installation has another state of them,
    ``backups`` the copies of the profiles that were replaced, relative to the
    new installation. ``messages`` are sentences about the launcher settings
    and the installed mods.
    """

    profiles: list[str] = field(default_factory=list[str])
    profiles_kept: list[str] = field(default_factory=list[str])
    backups: list[Path] = field(default_factory=list[Path])
    mods: list[MovedMod] = field(default_factory=list[MovedMod])
    failed: list[MoveFailure] = field(default_factory=list[MoveFailure])
    messages: list[str] = field(default_factory=list[str])


@dataclass(frozen=True)
class WaitingMods:
    """The mods active in the old installation at the last move that are not here yet.

    ``source`` is ``None`` when nothing was ever moved into the folder.
    ``checked`` and ``notice`` mean what they do in :class:`MovePlan`.
    """

    source: Path | None = None
    source_version: str = ""
    mods: list[MoveMod] = field(default_factory=list[MoveMod])
    checked: bool = True
    notice: str = ""


@dataclass(frozen=True)
class _Installation:
    """A folder that is set up in sptmod; ``version`` is empty when it cannot be read."""

    layout: GameLayout
    repo: Repo
    version: str


@dataclass(frozen=True)
class _Outlook:
    """Which mods have a version for the SPT version ``spt_version``, by Forge ID.

    ``notice`` says why that is not known, empty when it is.
    """

    spt_version: str
    versions: Mapping[int, str]
    notice: str


def plan_move(
    path: Path,
    source: Path,
    progress: Progress | None = None,
    *,
    db_path: Path | None = None,
    client: ForgeClient | None = None,
    store_path: Path | None = None,
) -> MovePlan:
    """Report what of the installation ``source`` can be moved into the new one at ``path``.

    Reads only, in both folders. Which mods have a version for the new SPT
    comes from the cached mod list; for each of those the Forge is asked once
    what else it needs.

    Args:
        path: The new installation.
        source: The old installation.
        progress: Optional callback, called for every question to the Forge.
        db_path: Catalog database path; defaults to :func:`default_db_path`.
        client: Forge API client; a default one is built when omitted.
        store_path: Where earlier moves are remembered; defaults to
            :func:`~sptmod.core.moves.default_moves_path`.

    Raises:
        NotAGameDirError: one of the folders is no SPT installation that is
            set up in sptmod, or the new SPT version cannot be read.
        InstallationTargetError: the folders lie in one another, or the new
            SPT is not newer than the old one.
        ModFileWriteError: something sptmod did in one of the folders was
            interrupted and has to be settled first.
        InvalidMetadataError: the record of earlier moves cannot be read.
        GitError: git failed.
    """
    new, old = _open_both(path, source)
    known = _known_mods(source)
    earlier = _earlier_move(store_path or default_moves_path(), path, source)
    groups = _grouped(known, _earlier_choices(earlier))
    candidates = {item.name: item.candidates for item in suggest_links(source, db_path=db_path).suggestions}
    outlook = _outlook(
        db_path,
        new.version,
        [
            *(mod.forge_id for mod in groups if mod.forge_id),
            *(candidate.mod_id for likely in candidates.values() for candidate in likely),
        ],
    )
    present = _known_mods(path)
    settings = old_settings.changed_settings(source)
    active = {mod.name for mod in known if mod.state in ACTIVE_STATES}
    mods = [
        replace(
            _judged(mod, present, outlook),
            enabled=not active.isdisjoint(mod.names),
            candidates=[
                replace(candidate, latest_version=outlook.versions[candidate.mod_id])
                for candidate in ([] if mod.forge_id else candidates.get(mod.names[0], []))
                if candidate.mod_id in outlook.versions
            ],
            settings=sorted(file for name in mod.names for file in settings.get(name, [])),
        )
        for mod in groups
    ]
    notice = outlook.notice
    if any(mod.state == "ready" for mod in mods):
        mods, notice = _check_needs(mods, present, new.version, progress, db_path, client)
    profiles = [
        _judged_profile(summary, old, new.layout, earlier.profiles.get(summary.profile_id))
        for summary in profile_summaries(old.layout)
    ]
    return MovePlan(
        source=source,
        source_version=old.version,
        spt_version=new.version,
        profiles=profiles,
        mods=mods,
        notes=_notes(new, profiles, mods),
        checked=not notice,
        notice=notice,
    )


def apply_move(
    path: Path,
    source: Path,
    profiles: Sequence[str] = (),
    mods: Sequence[int] = (),
    replace_profiles: Sequence[str] = (),
    share_prefix: bool = False,
    progress: Progress | None = None,
    *,
    db_path: Path | None = None,
    client: ForgeClient | None = None,
    store_path: Path | None = None,
) -> MoveResult:
    """Move ``profiles`` and ``mods`` of the installation ``source`` into the new one at ``path``.

    Nothing in ``source`` changes. The settings of the launcher come first,
    then all profiles in one step, then every mod with what it needs, in the
    version for the new SPT. What is there already is skipped, so the call can
    be repeated after an interruption, and it can be made for one mod after
    the other. A mod that cannot be installed is reported and does not keep
    the others from it.

    Args:
        path: The new installation.
        source: The old installation.
        profiles: The IDs of the profiles to copy.
        mods: The Forge IDs of the mods to install. For a mod without a link
            that is the one the player chose.
        replace_profiles: The profiles of ``profiles`` that may replace the one
            the new installation has. That one is copied into the game's own
            backups folder first.
        share_prefix: Whether the new installation uses the Wine prefix of the
            old one.
        progress: Optional callback, naming which mod of how many it is.
        db_path: Catalog database path; defaults to :func:`default_db_path`.
        client: Forge API client; a default one is built when omitted.
        store_path: Where the move is remembered; defaults to
            :func:`~sptmod.core.moves.default_moves_path`.

    Raises:
        NotAGameDirError: see :func:`plan_move`.
        InstallationTargetError: see :func:`plan_move`.
        InvalidPathError: the old installation has no such profile, or it
            cannot be read. Nothing has changed then.
        NoCompatibleVersionError: a chosen mod is not in the mod catalog.
            Nothing has changed then.
        CatalogUnavailableError: a mod was chosen and the catalog cannot be
            opened. Nothing has changed then.
        DirtyTreeError: the new folder holds files sptmod does not manage.
        GameRunningError: the SPT server or client is running.
        OperationInProgressError: another operation holds the new folder.
        ModFileWriteError: the settings, a profile or the record could not be
            written.
        ForgeUnavailableError: the Forge is out of reach. What was moved
            before stays, and the same call goes on.
        InvalidMetadataError: the record of earlier moves cannot be read.
        GitError: git failed.
    """
    ensure_game_not_running()
    new, old = _open_both(path, source)
    contents = {profile_id: _profile_to_copy(old.layout, profile_id) for profile_id in profiles}
    store = store_path or default_moves_path()
    earlier = _earlier_move(store, path, source)
    wanted, active = _mods_to_install(source, mods, _earlier_choices(earlier), db_path)
    if progress is not None:
        progress(step="profiles", percent=0, message="Settings of the launcher and profiles")
    with game_lock(path, "moving your profiles", progress):
        replaced = _to_be_replaced(new, contents, replace_profiles)
        _remember(
            store, path, RecordedMove(source.resolve(), old.version, active, {**earlier.profiles, **replaced})
        )
        messages = old_settings.carry_launcher_settings(source, path, share_prefix=share_prefix)
        kept, backups = _put_profiles(new, contents, replace_profiles, old.version)
    failures, warnings = _install_mods(path, wanted, progress, db_path, client)
    present = _known_mods(path)
    found = {mod_id: _installed_as(present, mod_id, wanted[mod_id]) for mod_id in wanted}
    return MoveResult(
        profiles=[profile_id for profile_id in contents if profile_id not in kept],
        profiles_kept=kept,
        backups=backups,
        mods=[MovedMod(mod.name, mod_id, mod.version) for mod_id, mod in found.items() if mod is not None],
        failed=[failure for failure in failures if found[failure.forge_id] is None],
        messages=[*messages, *warnings],
    )


def list_waiting_mods(path: Path, *, db_path: Path | None = None, store_path: Path | None = None) -> WaitingMods:
    """Return the mods of the old installation the new one at ``path`` still lacks.

    These are the ones that were active there at the last move, judged by the
    cached mod list as it is now. Neither the Forge nor the old folder is
    asked, so whether something a mod needs is missing shows only when it is
    installed.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory, or its SPT
            version cannot be read.
        InvalidMetadataError: the record of the move cannot be read.
        GitError: git failed.
    """
    detect_layout(path)
    move = load_move(store_path or default_moves_path(), path)
    if move is None:
        return WaitingMods()
    present = _known_mods(path)
    outlook = _outlook(db_path, required_spt_version(path), [mod.forge_id for mod in move.mods if mod.forge_id])
    judged = [_judged(mod, present, outlook) for mod in move.mods]
    return WaitingMods(
        source=move.source,
        source_version=move.source_version,
        mods=[mod for mod in judged if mod.state != "installed"],
        checked=not outlook.notice,
        notice=outlook.notice,
    )


def _open_both(path: Path, source: Path) -> tuple[_Installation, _Installation]:
    """Return the new and the old installation, made sure that the one can follow the other.

    A change of the new one that was interrupted is no obstacle: it is undone
    before anything is changed there.
    """
    new, old = _open(path), _open(source)
    try:
        refuse_overlap(source, path)
    except InstallationTargetError as error:
        raise InstallationTargetError(
            f"{source} and {path} are the same installation or lie in one another. Choose two separate folders."
        ) from error
    if interrupted(source):
        raise _unsettled(source)
    version = required_spt_version(path)
    is_newer = (
        compare_versions(version, old.version) > 0
        if _is_known(old.version)
        else new.layout.is_il2cpp and not old.layout.is_il2cpp
    )
    if not is_newer:
        raise InstallationTargetError(
            f"SPT {version} in {path} is not newer than SPT {old.version or 'of an unknown version'} in {source}. "
            f"A profile cannot go back to an older SPT, so you can only move to a newer one."
        )
    return new, old


def _open(folder: Path) -> _Installation:
    """Return the installation in ``folder`` without changing anything there.

    Raises:
        NotAGameDirError: it is none, or it is not set up in sptmod.
        ModFileWriteError: reading it would repair what a crash left behind.
        GitError: git failed.
    """
    layout = detect_layout(folder)
    refuse_unfinished(folder)
    repo = Repo(folder)
    if repo.is_ours():
        if has_lost_head(repo):
            raise _unsettled(folder)
        if repo.head():
            return _Installation(layout, repo, resolve_spt_version(layout, repo) or "")
    raise NotAGameDirError(
        f"{folder} is not set up in sptmod yet. Choose that folder in the app, or run 'sptmod init' in it, "
        f"and try again."
    )


def _unsettled(folder: Path) -> ModFileWriteError:
    return ModFileWriteError(
        f"Something sptmod did in {folder} was interrupted. Open it in sptmod once, so that it is put "
        f"in order, and try again."
    )


def _is_known(version: str) -> bool:
    return any(version_key(version))


def _known_mods(path: Path) -> list[ModInfo]:
    """Return the active and disabled mods of ``path``, by name."""
    return sorted(
        (mod for mod in list_mods(path, include_all=True) if mod.state != ModState.REMOVED),
        key=lambda mod: (mod.name.casefold(), mod.name),
    )


def _grouped(mods: Iterable[ModInfo], choices: Mapping[str, int]) -> list[RecordedMod]:
    """Return ``mods`` with the parts of one mod as one.

    ``choices`` are the Forge IDs the player chose for mods without a link. The
    version is the one of the first part that is active.
    """
    groups: dict[int | str, list[ModInfo]] = {}
    for mod in mods:
        forge_id = int(mod.forge_id) if mod.forge_id.isdecimal() else choices.get(mod.name)
        groups.setdefault(forge_id or mod.name, []).append(mod)
    return [
        RecordedMod(
            names=[mod.name for mod in parts],
            forge_id=key if isinstance(key, int) else None,
            version=min(parts, key=lambda mod: mod.state not in ACTIVE_STATES).version,
        )
        for key, parts in groups.items()
    ]


def _earlier_move(store: Path, path: Path, source: Path) -> RecordedMove:
    """Return what was moved from ``source`` to ``path`` before, an empty record for nothing."""
    move = load_move(store, path)
    return move if move is not None and move.source == source.resolve() else RecordedMove(source.resolve(), "")


def _earlier_choices(move: RecordedMove) -> dict[str, int]:
    """Return which mods of the Forge the mods of the old installation were taken for in earlier moves."""
    return {name: mod.forge_id for mod in move.mods if mod.forge_id for name in mod.names}


def _outlook(db_path: Path | None, spt_version: str, mod_ids: Iterable[int]) -> _Outlook:
    """Look the versions of ``mod_ids`` for ``spt_version`` up in the cached mod list."""
    versions: dict[int, str] = {}
    try:
        with open_catalog(db_path) as catalog:
            if catalog.last_synced_at() is None:
                return _Outlook(spt_version, versions, CATALOG_MISSING_NOTICE)
            for mod_id in mod_ids:
                if catalog.get_versions(mod_id, compatible_with=spt_version):
                    versions[mod_id] = catalog.resolve_version(mod_id, spt_version=spt_version).version
    except CatalogUnavailableError:
        return _Outlook(spt_version, versions, CATALOG_UNREADABLE_NOTICE)
    return _Outlook(spt_version, versions, "")


def _judged(mod: RecordedMod, present: Sequence[ModInfo], outlook: _Outlook) -> MoveMod:
    """Say what the cached mod list lets one expect of moving ``mod``."""
    judged = MoveMod(names=mod.names, forge_id=mod.forge_id, version=mod.version, enabled=True, state="installed")
    if _installed_as(present, mod.forge_id, mod.names) is not None:
        return judged
    if mod.forge_id is None:
        return replace(judged, state="unlinked", reason=_NOT_LINKED)
    if mod.forge_id in outlook.versions:
        return replace(judged, state="ready", new_version=outlook.versions[mod.forge_id])
    reason = (
        f"It is not known whether there is a version for SPT {outlook.spt_version}."
        if outlook.notice
        else f"There is no version for SPT {outlook.spt_version} yet."
    )
    return replace(judged, state="waiting", reason=reason)


def _installed_as(present: Iterable[ModInfo], forge_id: int | None, names: Collection[str]) -> ModInfo | None:
    """Return the mod of ``present`` that is the one ``forge_id`` or ``names`` stand for.

    The link decides. A name counts only while one of the two has none.
    """
    folded = {name.casefold() for name in names}
    return next(
        (
            mod
            for mod in present
            if (forge_id and mod.forge_id == str(forge_id))
            or (mod.name.casefold() in folded and not (forge_id and mod.forge_id))
        ),
        None,
    )


def _check_needs(
    mods: Sequence[MoveMod],
    present: Sequence[ModInfo],
    spt_version: str,
    progress: Progress | None,
    db_path: Path | None,
    client: ForgeClient | None,
) -> tuple[list[MoveMod], str]:
    """Return ``mods`` with the ready ones blocked whose needs cannot be met, and a notice.

    The notice says that the Forge could not be asked, empty when it could.
    """
    judged = list(mods)
    ready = [number for number, mod in enumerate(mods) if mod.state == "ready"]
    with open_catalog(db_path) as catalog, _forge(client) as forge:
        for done, number in enumerate(ready):
            mod = mods[number]
            if progress is not None:
                progress(step="check", percent=100 * done // len(ready), message=f"Checking what {mod.names[0]} needs")
            try:
                plan_install(mod.forge_id or 0, None, catalog, forge, present, spt_version)
            except ForgeUnavailableError:
                return judged, _FORGE_OUT_OF_REACH
            except SptmodError as error:
                judged[number] = replace(mod, state="blocked", reason=str(error))
    return judged, ""


def _forge(client: ForgeClient | None) -> AbstractContextManager[ForgeClient]:
    """Return ``client``, or one that gives up when the Forge does not answer once: many mods would wait."""
    return ForgeClient(waits_again=False) if client is None else nullcontext(client)


def _judged_profile(
    summary: ProfileSummary, old: _Installation, new: GameLayout, replaced: str | None
) -> MoveProfile:
    """Say what copying the profile ``summary`` describes would do.

    ``replaced`` is what an earlier move found in its place, ``None`` without one.
    """
    judged = MoveProfile(
        file=summary.file,
        profile_id=summary.profile_id,
        nickname=summary.nickname,
        level=summary.level,
        side=summary.side,
        state="unreadable",
    )
    if not _PROFILE_ID.fullmatch(summary.profile_id):
        return replace(judged, reason=_NO_PROFILE_ID)
    read = _read_profile(old.layout.root / old.layout.profiles_dir / summary.file)
    if read is None:
        return replace(judged, reason=UNREADABLE_PROFILE)
    content, document = read
    judged = replace(judged, state="ready", unproven=not (_is_proven(old.version) and _is_proven(_spt_of(document))))
    target = new.root / new.profiles_dir / summary.file
    if not os.path.lexists(target):
        return judged
    present = _content_of(target)
    if present == content:
        return replace(judged, state="same")
    has_changed = replaced is not None and _digest(present) != replaced
    return replace(
        judged,
        state="there",
        reason=_CHANGED_SINCE if has_changed else _OTHER_CONTENT,
        changed_since_move=has_changed,
    )


def _read_profile(file: Path) -> tuple[bytes, dict[str, Json]] | None:
    """Return the content of a profile, read once, and what it says; ``None`` when it is no profile."""
    content = _content_of(file)
    if content is None:
        return None
    try:
        document: Json = json.loads(content)
    except ValueError:
        return None
    return (content, document) if isinstance(document, dict) else None


def _content_of(file: Path) -> bytes | None:
    try:
        return file.read_bytes()
    except OSError:
        return None


def _digest(content: bytes | None) -> str:
    """Return the SHA-256 of ``content``, empty for nothing."""
    return "" if content is None else hashlib.sha256(content).hexdigest()


def _spt_of(profile: Mapping[str, Json]) -> str:
    """Return what the profile says about the SPT it was last used with, empty for nothing."""
    spt = profile.get("spt")
    version = spt.get("version") if isinstance(spt, dict) else None
    return version if isinstance(version, str) else ""


def _is_proven(version: str) -> bool:
    found = _LEADING_VERSION.match(version)
    return found is not None and compare_versions(found[1], _PROVEN_SINCE) >= 0


def _notes(new: _Installation, profiles: Sequence[MoveProfile], mods: Sequence[MoveMod]) -> list[str]:
    """Return what the player should know before moving, one sentence each."""
    notes: list[str] = []
    movable = [profile for profile in profiles if profile.state != "unreadable"]
    if movable:
        notes.append(
            "The server converts a profile at its first start and it cannot go back, "
            "but the old installation keeps its own."
        )
    if movable and new.layout.is_il2cpp:
        notes += [
            "The story stays locked in a moved profile until you wipe it or take a prestige.",
            "SPT 5.0 sets items of missing mods aside and gives them back once the mod is there.",
            "Items of missing mods that your scav carries are lost.",
        ]
        if any(profile.unproven for profile in movable):
            notes.append(
                f"It is unproven that this also works for profiles last used before SPT {_PROVEN_SINCE}."
            )
    if mods:
        notes += [
            "The settings of your mods are not carried over, so set them again in the new installation.",
            "Your mod sets are not carried over.",
        ]
    return notes


def _profile_to_copy(layout: GameLayout, profile_id: str) -> bytes:
    """Return the content of the profile ``profile_id``, which is complete.

    Raises:
        InvalidPathError: there is no such profile, or it cannot be read.
    """
    file = layout.root / layout.profiles_dir / f"{profile_id}.json"
    if not _PROFILE_ID.fullmatch(profile_id) or not file.is_file():
        raise InvalidPathError(f"There is no player profile {profile_id} in {layout.root}. Nothing was changed.")
    read = _read_profile(file)
    if read is None:
        raise InvalidPathError(f"The player profile {profile_id} cannot be read. Nothing was changed.")
    return read[0]


def _mods_to_install(
    source: Path, mods: Sequence[int], choices: dict[str, int], db_path: Path | None
) -> tuple[dict[int, list[str]], list[RecordedMod]]:
    """Return the names of ``mods``, given as Forge IDs, and every active mod of ``source`` to remember.

    An ID no mod of ``source`` is linked to is the player's choice for the
    unlinked mods it was suggested for. ``choices`` are the earlier ones.

    Raises:
        NoCompatibleVersionError: a chosen mod is not in the cached mod list.
        CatalogUnavailableError: the cached mod list cannot be opened.
    """
    known = _known_mods(source)
    linked = {mod.forge_id for mod in _grouped(known, choices)}
    chosen = _catalog_names([mod_id for mod_id in mods if mod_id not in linked], db_path)
    if chosen:
        suggested = {
            item.name: candidate.mod_id
            for item in suggest_links(source, db_path=db_path).suggestions
            for candidate in item.candidates
            if candidate.mod_id in chosen
        }
        choices = {**choices, **suggested, **{name: mod_id for name, mod_id in choices.items() if mod_id in mods}}
    names = {mod.forge_id: mod.names for mod in _grouped(known, choices)}
    return (
        {mod_id: names.get(mod_id) or [chosen[mod_id]] for mod_id in mods},
        _grouped([mod for mod in known if mod.state in ACTIVE_STATES], choices),
    )


def _catalog_names(mod_ids: Collection[int], db_path: Path | None) -> dict[int, str]:
    """Return the names of the mods ``mod_ids`` on the Forge.

    Raises:
        NoCompatibleVersionError: the cached mod list does not have one of them.
        CatalogUnavailableError: the cached mod list cannot be opened.
    """
    if not mod_ids:
        return {}
    names: dict[int, str] = {}
    with open_catalog(db_path) as catalog:
        for mod_id in mod_ids:
            row = catalog.get_mod(mod_id)
            if row is None:
                raise NoCompatibleVersionError(
                    f"The Forge mod {mod_id} is not in the mod catalog. Nothing was changed. "
                    f"Sync the catalog and try again."
                )
            names[mod_id] = row.name
    return names


def _remember(store: Path, path: Path, move: RecordedMove) -> None:
    try:
        save_move(store, path, move)
    except OSError as error:
        raise ModFileWriteError(
            f"{store} could not be written, so nothing was moved: {error.strerror or error}."
        ) from error


def _to_be_replaced(
    new: _Installation, contents: Mapping[str, bytes], replaceable: Collection[str]
) -> dict[str, str]:
    """Return the digest of what the profiles ``contents`` will take the place of, empty for nothing."""
    folder = new.layout.root / new.layout.profiles_dir
    present = {profile_id: _content_of(folder / f"{profile_id}.json") for profile_id in contents}
    return {
        profile_id: _digest(content)
        for profile_id, content in present.items()
        if content != contents[profile_id] and (content is None or profile_id in replaceable)
    }


def _put_profiles(
    new: _Installation, contents: Mapping[str, bytes], replaceable: Collection[str], old_version: str
) -> tuple[list[str], list[Path]]:
    """Write ``contents`` as the profiles of ``new``, all or none.

    Returns:
        The IDs left alone because there is another state of them, and the
        copies of the ones that were replaced.
    """
    root = new.layout.root
    coming: dict[Path, bytes] = {}
    replaced: list[Path] = []
    kept: list[str] = []
    for profile_id, content in contents.items():
        file = new.layout.profiles_dir / f"{profile_id}.json"
        if os.path.lexists(root / file):
            if _content_of(root / file) == content:
                continue
            if profile_id not in replaceable:
                kept.append(profile_id)
                continue
            replaced.append(file)
        coming[file] = content
    if not coming:
        return kept, []
    ensure_installable(new.repo)
    step = Step(
        message=f"{SNAPSHOT_PREFIX}profiles moved from SPT {old_version}".rstrip(),
        changes={file: TreeEntry(MODE_FILE, new.repo.store_content(content)) for file, content in coming.items()},
    )
    backups = back_up_profiles(root, replaced)
    try:
        apply_change(new.repo, "moving your profiles", [step], subject="player profiles")
    except BaseException:
        # Stopped at the very end the change is complete, and the copies are all that is left of the old state.
        pairs = zip(replaced, backups, strict=True)
        if all(_content_of(root / file) == _content_of(root / copy) for file, copy in pairs):
            drop_backups(root, backups)
        raise
    return kept, backups


def _install_mods(
    path: Path,
    wanted: Mapping[int, list[str]],
    progress: Progress | None,
    db_path: Path | None,
    client: ForgeClient | None,
) -> tuple[list[MoveFailure], list[str]]:
    """Install every mod of ``wanted`` that is missing and return what failed and the warnings.

    Raises:
        SptmodError: nothing can be installed into the folder at all.
    """
    failures: list[MoveFailure] = []
    warnings: list[str] = []
    with _forge(client) as forge:
        for done, (mod_id, names) in enumerate(wanted.items()):
            report = _counted(progress, done, len(wanted), names[0])
            if report is not None:
                report(step="check", percent=0, message="starting")
            if _installed_as(_known_mods(path), mod_id, names) is not None:
                continue
            try:
                result = install_mod(path, mod_id, progress=report, db_path=db_path, client=forge)
            except SptmodError as error:
                cause = error.cause if isinstance(error, PartialInstallError) else error
                # One file can be out of reach while the Forge answers; without the Forge no other mod works either.
                if isinstance(cause, _FOLDER_ERRORS) or (
                    isinstance(cause, ForgeUnavailableError) and not forge.ping()
                ):
                    raise cause from error
                failures.append(MoveFailure(names[0], mod_id, str(error)))
            else:
                warnings += [warning.message for entry in result.installed for warning in entry.warnings]
    return failures, warnings


def _counted(progress: Progress | None, done: int, total: int, name: str) -> Progress | None:
    """Return ``progress`` for the mod after ``done`` of ``total``, as a part of the whole."""
    if progress is None:
        return None

    furthest = 0

    def report(step: str, percent: int, message: str) -> None:
        # Downloading and installing count from zero each.
        nonlocal furthest
        furthest = max(furthest, (100 * done + percent) // total)
        doing = "finishing" if step == InstallStep.COMMIT else message.replace("the working tree", "the game folder")
        progress(step="mods", percent=furthest, message=f"{name} ({done + 1} of {total}): {doing}")

    return report
