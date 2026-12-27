"""Building blocks shared by the service modules.

Constants, repo mod lookups, game-layout path translation and the progress and
catalog plumbing every other module in :mod:`sptmod.core.services` builds on.
Nothing here is part of the public service surface; the package facade does not
re-export it.
"""

import sqlite3
from collections.abc import Collection, Sequence
from dataclasses import replace
from datetime import datetime
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Final

from sptmod.core.archive import (
    CANONICAL_RUNTIME_DIR,
    CLIENT_PATCHERS_TARGET,
    ArchiveLayout,
    mod_files_in,
)
from sptmod.core.conflicts import is_protected
from sptmod.core.errors import (
    AmbiguousModError,
    CatalogUnavailableError,
    ModNotFoundError,
    NotAGameDirError,
)
from sptmod.core.forge.catalog import Catalog
from sptmod.core.game_dir import (
    PLUGINS_DIR,
    GameLayout,
    detect_layout,
    is_spt_own_path,
    resolve_spt_version,
)
from sptmod.core.models import (
    ACTIVE_STATES,
    MOD_STATES,
    MOD_TYPES,
    TRAILER_MOD,
    TRAILER_MOD_LINK,
    TRAILER_MOD_STATE,
    TRAILER_MOD_TYPE,
    CommitInfo,
    Conflict,
    ConflictKind,
    ModInfo,
    ModState,
    Progress,
)
from sptmod.core.modmeta import mod_info_from_commit
from sptmod.core.ownership import SNAPSHOT_PREFIX
from sptmod.core.repo import Repo


class InstallStep(StrEnum):
    """The phases an install or update reports progress for."""

    CHECK = "check"
    EXTRACT = "extract"
    ANCHOR = "anchor"
    METADATA = "metadata"
    CONFLICTS = "conflicts"
    COPY = "copy"
    COMMIT = "commit"


INSTALL_STEPS: Final[tuple[InstallStep, ...]] = tuple(InstallStep)


_STEP_PERCENT: Final[dict[InstallStep, int]] = {
    InstallStep.CHECK: 0,
    InstallStep.EXTRACT: 10,
    InstallStep.ANCHOR: 30,
    InstallStep.METADATA: 45,
    InstallStep.CONFLICTS: 60,
    InstallStep.COPY: 75,
    InstallStep.COMMIT: 90,
}


DEPENDENCY_KINDS: Final[tuple[ConflictKind, ...]] = (
    "missing-dependency",
    "dependency-version",
)


UNSET_DATE: Final = datetime.min

# The subject of the snapshot securing game files an SPT update rewrote; both
# the snapshot and the undo of a version change go by it.
GAME_FILES_SNAPSHOT: Final = f"{SNAPSHOT_PREFIX}game files updated"
# The subject of the snapshot that records the program files of a repository
# from before they were tracked. They were there all along, so it is no
# version change and nothing to undo.
PROGRAM_FILES_SNAPSHOT: Final = f"{SNAPSHOT_PREFIX}program files recorded"


def current_mods(repo: Repo) -> list[ModInfo]:
    """Return one entry per mod, newest first.

    Commits that only change a mod's state -- disabling and removing -- carry
    ``Mod`` and ``Mod-State`` but none of the descriptive trailers, so a mod is
    described by its youngest full mod commit while state, commit
    hash and date come from its youngest commit of any kind. The commit that
    links a mod to the Forge describes it and is none of the latter.
    """
    return mods_in(repo.log())


def mods_in(commits: Sequence[CommitInfo]) -> list[ModInfo]:
    """Return what :func:`current_mods` does for the history ``commits``, newest first."""
    return [mod for mod in _recorded_mods(commits) if not is_spt_own_path(Path(mod.source))]


def spt_parts_in(commits: Sequence[CommitInfo]) -> list[ModInfo]:
    """Return the parts of SPT an older version adopted, not knowing them as such."""
    return [mod for mod in _recorded_mods(commits) if is_spt_own_path(Path(mod.source))]


def _recorded_mods(commits: Sequence[CommitInfo]) -> list[ModInfo]:
    heads: dict[str, CommitInfo] = {}
    described: dict[str, ModInfo] = {}
    for commit in commits:
        name = commit.trailers.get(TRAILER_MOD, "")
        if not name:
            continue
        if TRAILER_MOD_LINK not in commit.trailers:
            heads.setdefault(name, commit)
        full = _described_mod(commit)
        if full is not None:
            described.setdefault(name, full)

    mods: list[ModInfo] = []
    for name, head in heads.items():
        detail = described.get(name)
        if detail is None:
            # Every install writes the full trailer set, so a mod without a
            # descriptive commit exists only in histories written by hand.
            continue
        state = _state_of(head)
        mods.append(
            replace(
                detail,
                state=state or detail.state,
                commit=head.hash,
                date=head.date,
            )
        )
    return mods


def _described_mod(commit: CommitInfo) -> ModInfo | None:
    if commit.trailers.get(TRAILER_MOD_TYPE, "") not in MOD_TYPES:
        return None
    return mod_info_from_commit(commit)


def _state_of(commit: CommitInfo) -> ModState | None:
    state = commit.trailers.get(TRAILER_MOD_STATE, "")
    return next((known for known in MOD_STATES if known == state), None)


def resolve_mod(mods: Sequence[ModInfo], name: str) -> ModInfo:
    """Return the one mod of ``mods`` named ``name``.

    The exact spelling decides; without it the name is matched
    case-insensitively.

    Raises:
        ModNotFoundError: no mod carries that name.
        AmbiguousModError: several mods differ only in casing and none is
            spelled exactly like ``name``.
    """
    matches = [mod for mod in mods if mod.name == name] or [
        mod for mod in mods if mod.name.casefold() == name.casefold()
    ]
    candidates = {mod.name for mod in matches}
    if not matches:
        raise ModNotFoundError(f"no installed mod named {name!r}")
    if len(candidates) > 1:
        raise AmbiguousModError(name, sorted(candidates))
    return matches[0]


def resolve_present_mod(mods: Sequence[ModInfo], name: str) -> ModInfo:
    """Return the active or disabled mod named ``name``, as :func:`resolve_mod` does.

    A removed mod is returned only when no other one matches in any casing.

    Raises:
        ModNotFoundError: no mod carries that name.
        AmbiguousModError: several mods differ only in casing and none is
            spelled exactly like ``name``.
    """
    present = [
        mod
        for mod in mods
        if mod.state != ModState.REMOVED and mod.name.casefold() == name.casefold()
    ]
    return resolve_mod(present or mods, name)


def resolve_active_mod(mods: Sequence[ModInfo], name: str) -> ModInfo:
    """Return the one active mod of ``mods`` named ``name``, as :func:`resolve_mod` does.

    ``mods`` holds the mods of every state: a name that is spelled exactly
    like a disabled mod never stands for an active one that differs in casing.

    Raises:
        ModNotFoundError: no active mod carries that name.
        AmbiguousModError: several active mods differ only in casing and none
            is spelled exactly like ``name``.
    """
    candidates = [
        mod for mod in mods if mod.name == name and mod.state != ModState.REMOVED
    ] or mods
    return resolve_mod([mod for mod in candidates if mod.state in ACTIVE_STATES], name)


def mod_prefixes(layout: GameLayout) -> tuple[Path, ...]:
    """Return the game-dir-relative paths mod content lives under."""
    return (*layout.server_mod_dirs, PLUGINS_DIR, CLIENT_PATCHERS_TARGET)


# How many names it takes to tell which mod a file belongs to: the deepest mod
# paths, such as ``<runtime>/user/mods``, and the entry in it.
_MOD_ENTRY_DEPTH: Final = 4


def owning_mod_dir(entry: Path, layout: GameLayout) -> Path | None:
    """Return the mod directory ``entry`` lies inside, or ``None``.

    A file directly below a mod path -- a loose DLL in ``BepInEx/plugins/`` --
    belongs to no directory and yields ``None``.
    """
    depth, top, _ = _place_of(entry, layout)
    return top if len(entry.parts) > depth else None


def mod_entry_of(file: Path, layout: GameLayout) -> Path | None:
    """Return the mod folder or loose mod file ``file`` belongs to, if any.

    SPT's own client files belong to none.
    """
    _, top, is_spt_own = _place_of(file, layout)
    return None if is_spt_own else top


def _place_of(file: Path, layout: GameLayout) -> tuple[int, Path | None, bool]:
    """Return the entry right below a mod path ``file`` is or lies in.

    With it come its depth and whether it is SPT's own. Asked for every file of
    an installation, so the answer is remembered by the names that decide it.
    """
    return _place_of_names(file.parts[:_MOD_ENTRY_DEPTH], layout)


@lru_cache(maxsize=16384)
def _place_of_names(names: tuple[str, ...], layout: GameLayout) -> tuple[int, Path | None, bool]:
    start = Path(*names)
    for prefix in mod_prefixes(layout):
        if start != prefix and start.is_relative_to(prefix):
            depth = len(prefix.parts) + 1
            entry = Path(*names[:depth])
            return depth, entry, is_spt_own_path(entry)
    return 0, None, False


def layout_sources(layout: ArchiveLayout) -> dict[Path, Path]:
    """Return the extracted file behind every target path of ``layout``."""
    return {
        mapping.target / source.relative_to(mapping.source): source
        for mapping in layout.mappings
        for source in mod_files_in(mapping.source)
    }


def for_game_layout(layout: ArchiveLayout, game_layout: GameLayout) -> ArchiveLayout:
    """Point the canonical server targets of ``layout`` at the detected runtime dir.

    Archives ship their content below ``SPT/`` or ``SPT_Runtime/`` regardless
    of the installation they are meant for, so ``find_anchor`` normalizes both
    to the canonical ``SPT/`` and the install translates that prefix
    to the runtime directory the game directory actually uses.
    """
    if game_layout.runtime_dir == CANONICAL_RUNTIME_DIR:
        return layout
    return replace(
        layout,
        mappings=[
            replace(mapping, target=_to_game_layout(mapping.target, game_layout))
            for mapping in layout.mappings
        ],
        files=[_to_game_layout(file, game_layout) for file in layout.files],
    )


def _to_game_layout(target: Path, game_layout: GameLayout) -> Path:
    """Translate one canonical archive target to the detected layout."""
    if not target.is_relative_to(CANONICAL_RUNTIME_DIR):
        return target
    return game_layout.runtime_dir / target.relative_to(CANONICAL_RUNTIME_DIR)


def report_step(
    progress: Progress | None,
    step: InstallStep,
    message: str,
    percent: int | None = None,
) -> None:
    """Report ``step`` through ``progress``, at its canonical percentage by default."""
    if progress is not None:
        progress(
            step=step,
            percent=_STEP_PERCENT[step] if percent is None else percent,
            message=message,
        )


def prefixed_progress(progress: Progress | None, prefix: str) -> Progress | None:
    """Return ``progress`` with ``prefix`` put in front of every message."""
    if progress is None:
        return None

    def report(step: str, percent: int, message: str) -> None:
        progress(step, percent, f"{prefix}: {message}")

    return report


def open_catalog(db_path: Path | None) -> Catalog:
    """Open the catalog cache, mapping filesystem and SQLite failures to a type.

    Raises:
        CatalogUnavailableError: the cache file or its directory cannot be
            created or opened.
    """
    try:
        return Catalog(db_path)
    except (OSError, sqlite3.Error) as error:
        raise CatalogUnavailableError(
            f"the catalog cache cannot be opened: {error}"
        ) from error


def detected_spt_version(path: Path) -> str | None:
    """Return the SPT version of the game directory at ``path``, or ``None``."""
    return resolve_spt_version(detect_layout(path), Repo(path))


def required_spt_version(path: Path) -> str:
    """Return the SPT version of ``path``, which Forge queries need exactly.

    Raises:
        NotAGameDirError: the version cannot be read.
    """
    version = detected_spt_version(path)
    if version is None:
        raise NotAGameDirError(
            f"the SPT version of {path} cannot be read, so Forge cannot be "
            f"queried for it"
        )
    return version


def unlinked_mods(mods: Sequence[ModInfo]) -> set[str]:
    """Return the active and disabled mods without a Forge ID, which may be the player's own work."""
    return {mod.name for mod in mods if mod.state != ModState.REMOVED and not mod.forge_id}


def blocked_message(name: str, blocking: Sequence[Conflict], protected: Collection[str] = ()) -> str:
    """Return the error text listing why installing ``name`` is blocked.

    ``protected`` are the mods that are not replaced whatever the player answers.
    """
    details = "; ".join(finding.message for finding in blocking)
    if any(is_protected(finding, protected) for finding in blocking):
        return (
            f"cannot install {name}: {details}. sptmod does not replace a mod that is not "
            f"linked to the Forge. Link it or remove it first."
        )
    return f"cannot install {name}: {details} (use --force to install anyway)"
