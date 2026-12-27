"""The life of an installed mod: remove, disable, enable and adopt.

Removing and toggling work on the files a mod owns and leave everything else in
place; adopting takes files that are already in the game directory and puts them
under management without moving them.
"""

import os.path
from dataclasses import dataclass, field, replace
from pathlib import Path

from sptmod.core.change import Step, apply_change, store_steps
from sptmod.core.errors import (
    ConflictError,
)
from sptmod.core.game_dir import (
    detect_layout,
)
from sptmod.core.models import (
    ACTIVE_STATES,
    ModInfo,
    ModState,
)
from sptmod.core.modmeta import (
    build_trailers,
)
from sptmod.core.ownership import Ledger, handover_trailers, last_active_ledger, present_ledger
from sptmod.core.records import Tree, TreeEntry
from sptmod.core.repo import Repo
from sptmod.core.services.adoption import adoption_step, adoption_target, describe_adoption
from sptmod.core.services.common import (
    mods_in,
    resolve_active_mod,
    resolve_present_mod,
)
from sptmod.core.services.kept_files import plan_return
from sptmod.core.services.profiles import (
    CleanupResult,
    PreparedCleanup,
    apply_with_cleanup,
    check_profile_residue,
    prepare_cleanup,
)
from sptmod.core.services.removal import plan_removal, provided_elsewhere
from sptmod.core.services.state import (
    ensure_installable,
    read_history,
)
from sptmod.core.workspace import (
    game_lock,
)

# The public surface of this module: the service functions behind the CLI and
# the RPC adapter, their result types, and the constants consumers read.


@dataclass(frozen=True)
class RemoveResult:
    """Outcome of :func:`remove_mod`.

    ``warnings`` holds db file read/parse errors from ID collection, each
    naming the file and the error. ``cleanup`` reports the profile cleanup
    that ran with the removal, and is absent when none was asked for.
    ``kept_files`` are the files the player or the game created in the folder
    of the mod; they left it too and come back when a mod uses it again.
    """

    name: str
    commit: str
    files: list[Path] = field(default_factory=list[Path])
    warnings: list[str] = field(default_factory=list[str])
    cleanup: CleanupResult | None = None
    kept_files: list[Path] = field(default_factory=list[Path])


@dataclass(frozen=True)
class ToggleResult:
    """Outcome of :func:`disable_mod` and :func:`enable_mod`.

    A no-op leaves ``commit`` and ``files`` empty and explains itself in
    ``notice``; ``state`` then holds the state the mod already had.
    ``kept_files`` are files the player or the game created in the folder of
    the mod that are kept, but not in the game folder: after disabling the ones
    that left with the mod, after enabling the ones whose folder is not there
    any more.
    """

    name: str
    state: ModState
    commit: str = ""
    files: list[Path] = field(default_factory=list[Path])
    notice: str = ""
    kept_files: list[Path] = field(default_factory=list[Path])


@dataclass(frozen=True)
class AdoptResult:
    """Outcome of :func:`adopt_mod`."""

    mod: ModInfo
    files: list[Path] = field(default_factory=list[Path])


def remove_mod(
    path: Path, name: str, force: bool = False, clean_profiles: bool = False
) -> RemoveResult:
    """Remove the active mod ``name`` from the game directory at ``path``.

    Checks the player profiles for residue of the mod, then deletes every file
    the mod owns, whichever of its versions brought it. Files it was written
    over come back. The commit carries the trailers ``Mod: <name>`` and
    ``Mod-State: removed``. Files the player or the game created in its folder
    go as well; a commit in front of it keeps them, and they come back when a
    mod using that folder is installed or enabled.
    When a later mod provides files of this one, nothing is changed and the
    error lists those files and mods.

    With ``clean_profiles`` the profiles are cleaned of the mod first, as
    :func:`clean_profile` does it and reported in
    :attr:`RemoveResult.cleanup`; either both happen or neither. The residue check is then skipped: what
    survives a cleanup is what no cleanup can attribute, and blocking the
    removal on it would defeat the purpose.

    Args:
        path: The tracked game directory.
        name: The name of the active mod to remove; matched case-insensitively.
        force: Ignore profile residues and remove anyway.
        clean_profiles: Clean the mod's content from the profiles before
            removing it, backing up and snapshotting the changes.

    Returns:
        The commit hash, affected files, warnings, and the cleanup result
        if profiles were cleaned.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory, or the profiles
            cannot be cleaned because SPT's own database cannot be read.
        ModNotFoundError: no active mod matches ``name``.
        AmbiguousModError: several mods match ``name``; the error lists them.
        ProfileResidueError: a profile still references content of the mod and
            neither ``force`` nor ``clean_profiles`` is set.
        DirtyTreeError: the working tree has uncommitted or untracked changes.
        GameRunningError: the SPT server or client is running.
        ModFileWriteError: a profile could not be backed up, a file to keep
            cannot be read, or a file could not be written or deleted; nothing
            has changed then.
        ConflictError: a later mod provides files of this one; names them and
            the mods providing them.
        GitError: git failed.
    """
    repo = Repo(path)
    with game_lock(path, f"removing {name}"):
        ledger = present_ledger(repo, detect_layout(path), ensure_installable(repo))

        mod = resolve_active_mod(mods_in(ledger.commits), name)
        removal = plan_removal(repo, detect_layout(path), ledger, mod, ModState.REMOVED)
        prepared = prepare_cleanup(repo, mod) if clean_profiles else None
        warnings = (
            list(prepared.result.warnings)
            if prepared is not None
            else check_profile_residue(repo, mod, force)
        )
        done, commits = apply_with_cleanup(
            repo,
            f"removing {mod.name}",
            prepared or PreparedCleanup(CleanupResult(mod=mod.name)),
            removal.steps,
            discard=list(removal.kept),
            emptied=removal.folders,
            present=ledger,
        )

    return RemoveResult(
        name=mod.name,
        commit=commits[-1],
        files=_without_kept(repo, commits[-1], removal.kept),
        warnings=warnings,
        cleanup=done if clean_profiles else None,
        kept_files=list(removal.kept),
    )


def disable_mod(path: Path, name: str) -> ToggleResult:
    """Disable the active mod ``name`` in the game directory at ``path``.

    Deletes the files of the mod the way :func:`remove_mod` does, with the
    trailers ``Mod: <name>`` and ``Mod-State: disabled``; the history keeps
    them for :func:`enable_mod`, and also the files the player or the game
    created in its folder. There is no ``.disabled`` folder; the state of a mod
    is the state of its youngest commit.

    A mod that is not active is left untouched and reported as a no-op through
    ``notice``.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory.
        ModNotFoundError: no mod named ``name`` was ever installed.
        AmbiguousModError: several mods match ``name``; the error lists them.
        DirtyTreeError: the working tree has uncommitted or untracked changes.
        GameRunningError: the SPT server or client is running.
        ConflictError: a later mod provides files of this one; names them and
            the mods providing them.
        ModFileWriteError: a file to keep cannot be read, or a file could not
            be deleted; nothing has changed.
        GitError: git failed.
    """
    repo = Repo(path)
    with game_lock(path, f"disabling {name}"):
        commits = read_history(repo)
        mod = resolve_present_mod(mods_in(commits), name)
        if mod.state not in ACTIVE_STATES:
            return ToggleResult(
                name=mod.name,
                state=mod.state,
                notice=f"{mod.name} is already {mod.state}, nothing to disable",
            )
        ledger = present_ledger(repo, detect_layout(path), ensure_installable(repo, commits))

        removal = plan_removal(repo, detect_layout(path), ledger, mod, ModState.DISABLED)
        commit_hash = apply_change(
            repo,
            f"disabling {mod.name}",
            removal.steps,
            discard=list(removal.kept),
            emptied=removal.folders,
            present=ledger,
        )[-1]

    return ToggleResult(
        name=mod.name,
        state=ModState.DISABLED,
        commit=commit_hash,
        files=_without_kept(repo, commit_hash, removal.kept),
        kept_files=list(removal.kept),
    )


def enable_mod(path: Path, name: str) -> ToggleResult:
    """Enable the disabled mod ``name`` in the game directory at ``path``.

    Puts every file the mod owned when it was disabled back with the content it
    had then, edited settings included, so the version the mod was last updated
    to returns. The commit carries the full trailer set with
    ``Mod-State: enabled``. Files the player or the game had created come back
    without being recorded, next to whatever is in their place by now, when the
    mod uses their folder; the others stay kept.

    A mod that is not disabled is left untouched and reported as a no-op
    through ``notice``.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory.
        ModNotFoundError: no mod named ``name`` was ever installed.
        AmbiguousModError: several mods match ``name``; the error lists them.
        DirtyTreeError: the working tree has uncommitted or untracked changes.
        GameRunningError: the SPT server or client is running.
        ConflictError: files of the mod are provided by another mod by now, or
            were put there by hand; names them.
        ModFileWriteError: a file could not be written; nothing has changed.
        GitError: git failed.
    """
    repo = Repo(path)
    with game_lock(path, f"enabling {name}"):
        commits = read_history(repo)
        mod = resolve_present_mod(mods_in(commits), name)
        if mod.state != ModState.DISABLED:
            return ToggleResult(
                name=mod.name,
                state=mod.state,
                notice=f"{mod.name} is {mod.state}, not disabled, nothing to enable",
            )
        now = present_ledger(repo, detect_layout(path), ensure_installable(repo, commits))

        files = _files_to_restore(repo, now, mod)
        step = Step(
            message=f"mod: {mod.name} {mod.version}",
            trailers={
                **build_trailers(replace(mod, state=ModState.ENABLED)),
                **handover_trailers(now, mod.name, files),
            },
            # Files an older version left behind make way.
            changes={**dict.fromkeys(now.owned(mod.name)), **files},
        )
        returning = plan_return(repo, detect_layout(path), now, mod.name, [step])
        commit_hash = apply_change(
            repo, f"enabling {mod.name}", returning.steps, unrecorded=returning.unrecorded, present=now
        )[-1]

    return ToggleResult(
        name=mod.name,
        state=ModState.ENABLED,
        commit=commit_hash,
        files=[mod_file.path for mod_file in repo.show_files(commit_hash)],
        kept_files=returning.still_kept,
    )


def adopt_mod(
    path: Path,
    target: Path,
    name_override: str | None = None,
    version_override: str | None = None,
) -> AdoptResult:
    """Take the untracked mod ``target`` into the repository at ``path``.

    Files that were recorded without belonging to a mod, because another one was
    put over them, are taken along.

    ``target`` is a mod folder or a single file below a server mod directory,
    ``BepInEx/plugins`` or ``BepInEx/patchers``, given absolute or relative to
    the game directory. Name and version come from its ``package.json``. What
    that does not say is taken from the folder or file name and the version
    resource of the main DLL, and a version nobody knows is ``0.0.0``; both
    overrides win over what was found. A name another mod has already gets an
    addition that tells them apart.

    Commits the files below ``target`` as a regular install commit
    ``mod: <name> <version>`` with the full trailer set, ``Mod-State:
    installed`` and ``Mod-Source`` set to the game-directory-relative path, so
    the mod afterwards appears in :func:`list_mods` and :func:`mod_files`.
    Only those files are staged; other pending changes stay untouched and the
    working tree may be dirty, which it is after an :func:`init_game_dir` of an
    installation that already had mods.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory, or ``target``
            lies outside it or below none of the mod paths.
        ModNotFoundError: ``target`` does not exist.
        ConflictError: ``target`` is part of SPT itself, an active mod already
            provides it, even when it also holds untracked files, it holds
            nothing new, or it cannot be managed: a developer copy, a link, or
            a mod with files that cannot be read or recorded.
        GitError: git failed or metadata contains invalid trailer values.
    """
    with game_lock(path, f"adopting {target.name}"):
        layout = detect_layout(path)
        repo = Repo(path)
        relative = adoption_target(path, layout, target)
        commits = read_history(repo)
        repo.write_whitelist(layout)
        ledger = present_ledger(repo, layout, commits)
        known = mods_in(ledger.commits)
        active = {mod.name for mod in known if mod.state in ACTIVE_STATES}
        owner = next(
            (
                ledger.owner(file)
                for file in ledger.layers
                if file.is_relative_to(relative) and ledger.owner(file) in active
            ),
            "",
        )
        if owner:
            raise ConflictError(f"cannot adopt {relative.as_posix()}: it is already provided by {owner}")
        draft = describe_adoption(path, layout, relative, known, (name_override, version_override))
        recorded = [file for file in ledger.tree if file.is_relative_to(relative) and not ledger.owner(file)]
        files = repo.store_files([*recorded, *repo.untracked_under(relative)])
        if not files:
            raise ConflictError(f"cannot adopt {relative.as_posix()}: it holds no files sptmod does not know already")
        step = adoption_step(draft, files)
        step = replace(step, trailers={**step.trailers, **handover_trailers(ledger, draft.name, files)})
        commit_hash = store_steps(repo, ledger.commit, [step])[0]
        repo.move_head(commit_hash)
        repo.tidy()
    return AdoptResult(
        mod=replace(draft, commit=commit_hash, date=repo.commit_info(commit_hash).date), files=list(files)
    )


def _without_kept(repo: Repo, commit: str, kept: Tree) -> list[Path]:
    """Return the files ``commit`` changed besides the ones it names as ``kept``."""
    return [mod_file.path for mod_file in repo.show_files(commit) if mod_file.path not in kept]


def _files_to_restore(repo: Repo, now: Ledger, mod: ModInfo) -> dict[Path, TreeEntry]:
    """Return the files ``mod`` had when it was disabled; ``now`` is the present ledger.

    Raises:
        ConflictError: some of them are provided by somebody else by now, or
            were put there by hand.
        GitError: git failed.
    """
    before = last_active_ledger(repo, detect_layout(repo.path), mod.name, now.commits)
    taken: dict[Path, str] = {}
    by_hand: list[str] = []
    files = {path: before.tree[path] for path in (*before.owned(mod.name), *before.shared(mod.name))}
    for path, entry in files.items():
        if path in now.tree and now.owner(path) == mod.name:
            continue
        if path in now.tree:
            # The very file the mod was written over before may be so again,
            # unless it has become somebody else's since.
            owner = now.owner(path)
            beneath = before.beneath(path, {owner})
            own = next(layer for layer in before.layers[path] if layer.owner == mod.name)
            is_beneath = beneath is not None and beneath.owner == owner and now.tree[path] == beneath.entry
            if is_beneath or (owner and now.tree[path].blob == entry.blob):
                continue
            if owner and own.is_same_file(now.layers[path][-1]):
                files[path] = now.tree[path]
            else:
                taken[path] = owner
        elif os.path.lexists(repo.path / path):
            by_hand.append(path.as_posix())
    if taken:
        raise provided_elsewhere(f"cannot enable {mod.name}", taken)
    if by_hand:
        raise ConflictError(
            f"cannot enable {mod.name}: {', '.join(by_hand)} was put there by "
            f"hand, move it out of the game folder first"
        )
    return files
