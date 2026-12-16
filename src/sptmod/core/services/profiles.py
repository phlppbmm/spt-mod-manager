"""Player profiles: listing, residue detection and cleanup.

Profiles are the game's own save files. This module reports what they contain,
finds the mod IDs a removed mod left behind and rewrites the profile documents
that a cleanup touches, keeping a timestamped backup of each one.
"""

import shutil
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from sptmod.core.change import Step, apply_change
from sptmod.core.errors import (
    InvalidPathError,
    ModFileWriteError,
    NotAGameDirError,
    ProfileResidueError,
)
from sptmod.core.game_dir import GameLayout, detect_layout
from sptmod.core.models import ModInfo, ProfileResidue, ProfileSummary
from sptmod.core.ownership import SNAPSHOT_PREFIX, Ledger
from sptmod.core.profile import (
    CheckResult,
    ModIds,
    all_ids,
    check_all,
    clean_document,
    collect_mod_ids,
    find_residues,
    parse_profile,
    profile_content,
    profile_paths,
    profile_summaries,
    read_vanilla_ids,
    without_vanilla,
)
from sptmod.core.records import MODE_FILE, TreeEntry
from sptmod.core.repo import Repo
from sptmod.core.services.common import current_mods, resolve_mod
from sptmod.core.services.state import ensure_installable
from sptmod.core.workspace import game_lock

# The game names its own profile backup directories this way.
_BACKUP_TIME_FORMAT: Final = "%Y-%m-%d_%H-%M-%S"


_UNTOUCHED_REASON: Final = (
    "sptmod cannot tell what these IDs are used for, so it leaves them alone"
)


@dataclass(frozen=True)
class UntouchedResidue:
    """Residue a profile cleanup leaves in place, and why it does.

    Attributes:
        residue: The residue that was not removed.
        reason: Why the cleanup cannot attribute and remove it.
    """

    residue: ProfileResidue
    reason: str


@dataclass(frozen=True)
class CleanupPlan:
    """What cleaning the profiles of one mod would remove.

    Attributes:
        mod: The mod the plan is for.
        profiles: The profile files the cleanup would change, by file name
            without the extension.
        removals: What would go, one entry per profile and category.
        untouched: What would stay, each with the reason it cannot be removed.
        warnings: Db files of the mod that could not be read and profiles that
            could not be understood.
    """

    mod: str
    profiles: list[str] = field(default_factory=list[str])
    removals: list[ProfileResidue] = field(default_factory=list[ProfileResidue])
    untouched: list[UntouchedResidue] = field(default_factory=list[UntouchedResidue])
    warnings: list[str] = field(default_factory=list[str])


@dataclass(frozen=True)
class CleanupResult:
    """Outcome of :func:`clean_profile`.

    Attributes:
        mod: The mod the profiles were cleaned of.
        profiles: The profile files that changed.
        backups: The copies of those files taken beforehand, relative to the
            game directory.
        removed: What was removed, one entry per profile and category.
        untouched: What stayed, each with the reason it cannot be removed.
        snapshot: The snapshot the change was secured in, empty when no
            profile changed.
        warnings: Db files of the mod that could not be read and profiles that
            could not be understood.
    """

    mod: str
    profiles: list[str] = field(default_factory=list[str])
    backups: list[Path] = field(default_factory=list[Path])
    removed: list[ProfileResidue] = field(default_factory=list[ProfileResidue])
    untouched: list[UntouchedResidue] = field(default_factory=list[UntouchedResidue])
    snapshot: str = ""
    warnings: list[str] = field(default_factory=list[str])


@dataclass(frozen=True)
class PreparedCleanup:
    """A profile cleanup that was worked out but has changed nothing yet.

    ``documents`` holds the new content of every profile that changes, by its
    path relative to the game directory; ``result`` still lacks the backups and
    the snapshot.
    """

    result: CleanupResult
    documents: dict[Path, bytes] = field(default_factory=dict[Path, bytes])


def list_profiles(path: Path) -> list[ProfileSummary]:
    """Describe the player profiles of the installation at ``path``.

    Reads only. Every profile file is listed, sorted by file name; a file that
    cannot be read is listed as unreadable with the reason instead of being
    dropped.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory.
    """
    return profile_summaries(detect_layout(path))


def check_profiles(path: Path) -> CheckResult:
    """Report which active mods the player profiles at ``path`` still reference.

    Reads only: neither the repository nor the profiles are changed, so
    residues are reported and never block.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory.
        GitError: git failed.
    """
    return check_all(Repo(path), detect_layout(path))


def plan_profile_cleanup(path: Path, mod_name: str) -> CleanupPlan:
    """Report what cleaning the profiles at ``path`` of ``mod_name`` removes.

    Reads only: neither the repository nor the profiles are changed, so the
    plan can be shown before anything is decided. It is built by the very code
    that does the cleaning, so it lists exactly what :func:`clean_profile`
    would remove. A mod that was already removed can still be planned for.

    Args:
        path: The tracked game directory.
        mod_name: The name of the mod to plan a cleanup for; matched
            case-insensitively.

    Returns:
        What would be removed and left untouched, per profile and category.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory, or SPT's own
            database cannot be read there.
        ModNotFoundError: no mod matches ``mod_name``.
        AmbiguousModError: several mods match ``mod_name``.
        GitError: git failed.
    """
    repo = Repo(path)
    layout = detect_layout(path)
    mod = resolve_mod(current_mods(repo), mod_name)
    ids = _removable_ids(repo, mod, layout)
    warnings = list(ids.warnings)
    profiles: list[str] = []
    removals: list[ProfileResidue] = []
    untouched: list[UntouchedResidue] = []
    for target in profile_paths(layout):
        parsed = parse_profile(target)
        if parsed is None:
            warnings.append(_unreadable_profile(target))
            continue
        cleaned = clean_document(parsed, ids)
        untouched.extend(_untouched_in(cleaned.untouched, target.stem))
        if cleaned.removed:
            profiles.append(target.stem)
            removals.extend(_found_in(cleaned.removed, target.stem))
    return CleanupPlan(
        mod=mod.name,
        profiles=profiles,
        removals=removals,
        untouched=untouched,
        warnings=warnings,
    )


def clean_profile(
    path: Path, mod_name: str, profiles: list[str] | None = None
) -> CleanupResult:
    """Remove the content of ``mod_name`` from the player profiles at ``path``.

    Cleans every profile, or only the ones named in ``profiles`` by their file
    name without the extension. A copy of each profile that changes is put
    into the backups folder the game uses itself, and the change is secured in
    a snapshot. Either every profile is cleaned or none. Profiles without anything to remove are not
    touched at all.

    Args:
        path: The tracked game directory.
        mod_name: The name of the mod to clean profiles of; matched
            case-insensitively.
        profiles: The file names (without extension) of profiles to clean, or
            ``None`` to clean every profile.

    Returns:
        What was removed and left untouched, the backup copies created, and
        the snapshot commit hash, empty when nothing changed.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory, or SPT's own
            database cannot be read there; nothing has changed then.
        ModNotFoundError: no mod matches ``mod_name``.
        AmbiguousModError: several mods match ``mod_name``.
        InvalidPathError: there is no profile with one of the given names.
        DirtyTreeError: the game folder holds files sptmod does not manage.
        GameRunningError: the SPT server or client is running.
        OperationInProgressError: another operation holds the game directory.
        ModFileWriteError: a profile could not be backed up or written; every
            profile is as it was then.
        GitError: git failed.
    """
    repo = Repo(path)
    with game_lock(path, f"cleaning profiles for {mod_name}"):
        ensure_installable(repo)
        mod = resolve_mod(current_mods(repo), mod_name)
        prepared = prepare_cleanup(repo, mod, profiles)
        if not prepared.documents:
            return prepared.result
        result, _ = apply_with_cleanup(
            repo,
            f"cleaning profiles for {mod.name}",
            prepared,
            [],
            subject="player profiles",
        )
        return result


def prepare_cleanup(
    repo: Repo, mod: ModInfo, profiles: list[str] | None = None
) -> PreparedCleanup:
    """Work out what cleaning the profiles of ``mod`` changes, writing nothing.

    Raises:
        NotAGameDirError: SPT's own database cannot be read.
    """
    layout = detect_layout(repo.path)
    ids = _removable_ids(repo, mod, layout)
    warnings = list(ids.warnings)
    documents: dict[Path, bytes] = {}
    removed: list[ProfileResidue] = []
    untouched: list[UntouchedResidue] = []
    for target in _selected_profiles(layout, profiles):
        parsed = parse_profile(target)
        if parsed is None:
            warnings.append(_unreadable_profile(target))
            continue
        cleaned = clean_document(parsed, ids)
        untouched.extend(_untouched_in(cleaned.untouched, target.stem))
        if cleaned.removed:
            path = target.relative_to(layout.root)
            documents[path] = profile_content(cleaned.document)
            removed.extend(_found_in(cleaned.removed, target.stem))
    return PreparedCleanup(
        result=CleanupResult(
            mod=mod.name,
            profiles=[path.stem for path in documents],
            removed=removed,
            untouched=untouched,
            warnings=warnings,
        ),
        documents=documents,
    )


def apply_with_cleanup(
    repo: Repo,
    operation: str,
    prepared: PreparedCleanup,
    steps: Sequence[Step],
    *,
    discard: Sequence[Path] = (),
    emptied: Sequence[Path] = (),
    present: Ledger | None = None,
    subject: str = "mod files",
) -> tuple[CleanupResult, list[str]]:
    """Clean the profiles and make the changes of ``steps`` as one change.

    Copies of the profiles are put into the game's own backups folder first;
    they go again when the change fails.

    Returns:
        The finished cleanup result and the commits made.

    Raises:
        ModFileWriteError: a profile could not be backed up, or a file could
            not be written; nothing has changed then.
        GitError: git failed.
    """
    chain = list(steps)
    if prepared.documents:
        # No mod trailer: the youngest commit carrying one is taken as the
        # mod's own, which would point it at a profile commit holding none of
        # its files.
        cleaned = Step(
            message=f"{SNAPSHOT_PREFIX}cleaned profiles for {prepared.result.mod}",
            changes={
                path: TreeEntry(MODE_FILE, repo.store_content(content))
                for path, content in prepared.documents.items()
            },
        )
        chain.insert(0, cleaned)
    backups = back_up_profiles(repo.path, list(prepared.documents))
    try:
        commits = apply_change(
            repo, operation, chain, discard=discard, emptied=emptied, present=present, subject=subject
        )
    except BaseException:
        drop_backups(repo.path, backups)
        raise
    return (
        replace(
            prepared.result,
            backups=backups,
            snapshot=commits[0] if prepared.documents else "",
        ),
        commits,
    )


def back_up_profiles(root: Path, profiles: Sequence[Path]) -> list[Path]:
    """Copy ``profiles`` into the game's own backups folder.

    Raises:
        ModFileWriteError: a copy could not be made; the ones made before it
            are gone again.
    """
    if not profiles:
        return []
    stamp = datetime.now(UTC).strftime(_BACKUP_TIME_FORMAT)
    folder = detect_layout(root).profile_backups_dir / stamp
    backups: list[Path] = []
    for profile in profiles:
        backup = folder / profile.name
        try:
            (root / folder).mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / profile, root / backup)
        except OSError as error:
            drop_backups(root, [*backups, backup])
            raise ModFileWriteError(
                f"the player profile {profile.name} could not be backed up, so "
                f"nothing was changed: {error}"
            ) from error
        backups.append(backup)
    return backups


def drop_backups(root: Path, backups: Sequence[Path]) -> None:
    """Delete the copies ``backups`` of a change that did not happen."""
    for backup in backups:
        with suppress(OSError):
            (root / backup).unlink(missing_ok=True)
            (root / backup).parent.rmdir()


def _removable_ids(repo: Repo, mod: ModInfo, layout: GameLayout) -> ModIds:
    """Return the content IDs ``mod`` adds to the ones SPT ships itself.

    Raises:
        NotAGameDirError: SPT's own database cannot be read, so nobody can say
            which of the IDs are the mod's.
    """
    ids = collect_mod_ids(repo, mod.commit, layout)
    if not all_ids(ids):
        return ids
    vanilla = read_vanilla_ids(layout)
    if vanilla is None:
        raise NotAGameDirError(
            f"The player profiles were not cleaned of {mod.name}: the item and "
            f"trader files of SPT in {layout.spt_data_dir.as_posix()} are missing "
            f"or cannot be read, so sptmod cannot tell the content of the mod "
            f"from SPT's own. Nothing was changed. Repair the SPT installation "
            f"and try again."
        )
    return without_vanilla(ids, vanilla)


def check_profile_residue(repo: Repo, mod: ModInfo, force: bool) -> list[str]:
    """Search every profile for content IDs of ``mod``.

    IDs SPT ships itself do not count, as far as its database can be read.
    Returns the collection warnings of ``collect_mod_ids`` and raises
    ``ProfileResidueError`` when a profile still references content of ``mod``
    unless ``force`` is set.
    """
    layout = detect_layout(repo.path)
    ids = collect_mod_ids(repo, mod.commit, layout)
    if all_ids(ids):
        ids = without_vanilla(ids, read_vanilla_ids(layout) or set())
    residues = [
        residue
        for profile in profile_paths(layout)
        for residue in find_residues(profile, ids)
    ]
    if residues and not force:
        raise ProfileResidueError(_residue_message(mod.name, residues), residues)
    return ids.warnings


def _selected_profiles(layout: GameLayout, profiles: list[str] | None) -> list[Path]:
    """Return the profile files named by ``profiles``, or all of them."""
    available = profile_paths(layout)
    if profiles is None:
        return available
    by_name = {path.stem: path for path in available}
    missing = sorted(set(profiles) - set(by_name))
    if missing:
        raise InvalidPathError(f"there is no player profile named {', '.join(missing)}")
    return [by_name[name] for name in profiles]


def _found_in(residues: Sequence[ProfileResidue], name: str) -> list[ProfileResidue]:
    """Return ``residues`` marked as found in the profile ``name``."""
    return [replace(residue, profile=name) for residue in residues]


def _untouched_in(
    residues: Sequence[ProfileResidue], name: str
) -> list[UntouchedResidue]:
    """Return the residues of profile ``name`` a cleanup has to leave alone."""
    return [
        UntouchedResidue(residue=residue, reason=_UNTOUCHED_REASON)
        for residue in _found_in(residues, name)
    ]


def _unreadable_profile(target: Path) -> str:
    return f"{target.name} could not be read and was left unchanged"


def _residue_message(name: str, residues: Sequence[ProfileResidue]) -> str:
    details = "; ".join(
        f"profile {residue.profile}: {residue.count} {residue.category} "
        f"({', '.join(residue.ids)})"
        for residue in residues
    )
    return (
        f"cannot remove {name}, player profiles still reference it: {details} "
        f"(use --force to remove anyway)"
    )
