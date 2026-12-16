"""What has to go, and what comes back, when a mod leaves the game directory."""

import os.path
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from sptmod.core.change import Step, apply_change
from sptmod.core.errors import ConflictError, ModFileWriteError
from sptmod.core.game_dir import GameLayout
from sptmod.core.models import (
    ACTIVE_STATES,
    TRAILER_MOD,
    TRAILER_MOD_KEPT_FILES,
    TRAILER_MOD_LINK,
    TRAILER_MOD_STATE,
    CommitInfo,
    ModInfo,
    ModState,
)
from sptmod.core.ownership import SNAPSHOT_PREFIX, Ledger, file_list, present_ledger, taken_out_at
from sptmod.core.records import MODE_LINKED_FOLDER, Tree, TreeEntry, folded, is_readable
from sptmod.core.repo import Repo
from sptmod.core.services.common import mod_entry_of, mods_in, owning_mod_dir
from sptmod.core.services.introduction import closed_below, files_left_alone, is_within


@dataclass(frozen=True)
class Removal:
    """Taking one mod out of the game directory.

    ``steps`` delete the files the mod owns, bringing back what they were
    written over. ``kept`` holds the files the player or the game created in
    its folders, which were never recorded: the first step records them and the
    last one deletes them as well. They stay when another active mod uses the
    same folder and may have written them, and so do the ones ``staying`` in a
    folder the next build uses, unless it ships a file of that name. Files that were there at setup and belong to no
    mod stay. ``folders`` are the mod's alone and go as far as they end up
    empty.
    """

    steps: list[Step]
    kept: Tree
    staying: list[Path]
    folders: list[Path]


def mod_folders(ledger: Ledger, layout: GameLayout, mods: Collection[str]) -> set[Path]:
    """Return the mod folders ``mods`` provide files in, shared ones included."""
    return {
        folder
        for path, layers in ledger.layers.items()
        if any(layer.owner in mods for layer in layers) and (folder := owning_mod_dir(path, layout)) is not None
    }


def plan_removal(
    repo: Repo,
    layout: GameLayout,
    ledger: Ledger,
    mod: ModInfo,
    state: ModState,
    next_build: Collection[Path] = (),
) -> Removal:
    """Return what taking ``mod`` out and leaving it in ``state`` changes.

    A file another mod came with just the same is left to that mod. ``ledger``
    is the present one, ``next_build`` the files replacing the mod at once.

    Raises:
        ConflictError: files of the mod were overwritten with other content
            since; the message names them and the mods providing them now.
        ModFileWriteError: a file or folder to keep cannot be read.
        GitError: git failed.
    """
    shared = ledger.shared(mod.name)
    covered = {path: owner for path, owner in ledger.covered(mod.name).items() if path not in shared}
    problem = f"cannot {'disable' if state == ModState.DISABLED else 'remove'} {mod.name}"
    if covered:
        raise provided_elsewhere(problem, covered)
    active = {other.name for other in mods_in(ledger.commits) if other.state in ACTIVE_STATES}
    folders = mod_folders(ledger, layout, {mod.name}) - mod_folders(ledger, layout, active - {mod.name})
    left_alone = files_left_alone(repo, layout, ledger.commits)
    others = {mod_entry_of(file, layout) for file in left_alone}
    unrecorded = [
        file for file in (repo.untracked_under(*sorted(folders)) if folders else []) if not is_within(file, left_alone)
    ]
    folders -= {owning_mod_dir(file, layout) for file in next_build}
    overwritten = {folded(file) for file in next_build}
    going = [file for file in unrecorded if owning_mod_dir(file, layout) in folders or folded(file) in overwritten]
    unreadable = [place for place in _unreadable(repo, folders, going) if not is_within(place, left_alone)]
    if unreadable:
        raise ModFileWriteError(
            f"{problem}: {unreadable[0].as_posix()} cannot be read, so sptmod could not "
            f"bring it back later. Make it readable and try again."
        )
    step = _removal_step(ledger, ledger.owned(mod.name), mod, state, active)
    steps = [step]
    kept = repo.store_files(going)
    if kept:
        steps = [
            Step(message=f"{SNAPSHOT_PREFIX}files kept of {mod.name}", changes=kept),
            replace(
                step,
                trailers={**step.trailers, TRAILER_MOD_KEPT_FILES: file_list(kept)},
                changes={**step.changes, **dict.fromkeys(kept)},
            ),
        ]
    return Removal(
        steps=steps,
        kept=kept,
        staying=[file for file in unrecorded if file not in kept],
        folders=sorted(folders - others),
    )


def _unreadable(repo: Repo, folders: Collection[Path], files: Sequence[Path]) -> list[Path]:
    """Return the folders at or below ``folders`` and the ``files`` nobody can read."""
    return [
        *closed_below(repo.path, sorted(folders)),
        *(file for file in files if not is_readable(repo.path / file)),
    ]


def secure_unmanaged(
    repo: Repo,
    layout: GameLayout,
    ledger: Ledger,
    mod: str,
    arriving: Collection[Path],
    leaving: Collection[Path] = (),
) -> Step | None:
    """Return the step recording the files nobody manages that ``mod`` is put over or next to.

    That is every such file in the mod folders it goes into, so all of it is
    there again when the mod goes; in a folder an active mod uses, only the
    ones it replaces. Files ``leaving`` in the same change do not count.
    ``None`` when there are none.

    Raises:
        ModFileWriteError: a file or folder to record cannot be read.
        GitError: git failed.
    """
    if not any(os.path.lexists(repo.path / (owning_mod_dir(file, layout) or file)) for file in arriving):
        return None
    present = [file for file in repo.untracked_under(Path(".")) if file not in leaving]
    covered = set(present).intersection(arriving)
    active = {other.name for other in mods_in(ledger.commits) if other.state in ACTIVE_STATES}
    used = mod_folders(ledger, layout, active)
    folders = {folder for file in arriving if (folder := owning_mod_dir(file, layout)) is not None} - used
    files = [file for file in present if file in covered or owning_mod_dir(file, layout) in folders]
    unreadable = _unreadable(repo, folders, files)
    if unreadable:
        raise ModFileWriteError(
            f"{mod} cannot be put there: {unreadable[0].as_posix()} cannot be read, so "
            f"sptmod could not bring it back later. Make it readable or move it out "
            f"of the folder, then try again."
        )
    if not files:
        return None
    return Step(message=f"{SNAPSHOT_PREFIX}files {mod} is put over", changes=repo.store_files(files))


def provided_elsewhere(problem: str, owners: dict[Path, str]) -> ConflictError:
    """Return the error for files that belong to somebody else by now."""
    blockers: dict[str, list[Path]] = {}
    for path, owner in sorted(owners.items()):
        blockers.setdefault(owner, []).append(path)
    unowned = blockers.pop("", [])
    details = [f"{_joined(paths)} is now provided by {owner}" for owner, paths in blockers.items()]
    if unowned:
        details.append(f"later changes to {_joined(unowned)} conflict")
    return ConflictError(f"{problem}: {'; '.join(details)}")


def remove_leftovers(repo: Repo, layout: GameLayout, commits: Sequence[CommitInfo]) -> bool:
    """Delete the files of disabled and removed mods that are still in place.

    Older versions brought the files of an earlier version back when an updated
    mod was disabled or removed, where the game kept loading them. Files in a
    folder an active mod uses stay, and nothing is deleted while one of the
    files was edited. They also stay while a mod is active that came after
    them: older versions recorded nowhere that such a mod shares a file.

    ``commits`` is the history as it is now. Returns whether files were deleted.

    Raises:
        ModFileWriteError: a file could not be read or deleted.
        GitError: git failed.
    """
    mods = mods_in(commits)
    inactive = [mod for mod in mods if mod.state not in ACTIVE_STATES]
    if not inactive:
        return False
    active = {mod.name for mod in mods if mod.state in ACTIVE_STATES}
    youngest_active = min(
        (
            position
            for position, commit in enumerate(commits)
            if commit.trailers.get(TRAILER_MOD) in active and TRAILER_MOD_LINK not in commit.trailers
        ),
        default=len(commits),
    )
    inactive = [mod for mod in inactive if (taken_out_at(commits, mod.name) or 0) < youngest_active]
    ledger = present_ledger(repo, layout, commits)
    in_use = mod_folders(ledger, layout, active)
    steps: list[Step] = []
    for mod in inactive:
        leftovers = [
            path
            for path, layer in ledger.owned(mod.name).items()
            if layer.entry.mode != MODE_LINKED_FOLDER and owning_mod_dir(path, layout) not in in_use
        ]
        if leftovers:
            steps.append(_removal_step(ledger, leftovers, mod, mod.state, active))
    if not steps or _any_edited(repo, ledger, [path for step in steps for path in step.changes]):
        return False
    apply_change(repo, "removing files of disabled and removed mods", steps, present=ledger)
    return True


def _any_edited(repo: Repo, ledger: Ledger, files: Sequence[Path]) -> bool:
    """Return whether one of ``files`` was edited or replaced since it was recorded."""
    modified = set(repo.modified())
    suspects = [path for path in files if path in modified]
    on_disk = repo.store_files(suspects, store=False)
    return any(
        (repo.path / path).is_dir() or (path in on_disk and on_disk[path].blob != ledger.tree[path].blob)
        for path in suspects
    )


def _removal_step(
    ledger: Ledger,
    files: Collection[Path],
    mod: ModInfo,
    state: ModState,
    active: Collection[str],
) -> Step:
    changes: dict[Path, TreeEntry | None] = {}
    for path in files:
        own, layer = ledger.layers[path][-1], ledger.beneath(path, active)
        # Edited settings the other mod came with just the same are as good for that one.
        if layer is not None:
            layer = own if layer.is_same_file(own) else layer
        changes[path] = layer.entry if layer else None
    return Step(
        message=f"mod: {mod.name} {state}",
        trailers={TRAILER_MOD: mod.name, TRAILER_MOD_STATE: state},
        changes=changes,
    )


def _joined(paths: Sequence[Path]) -> str:
    return ", ".join(path.as_posix() for path in paths)
