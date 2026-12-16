"""What has to go, and what comes back, when a mod leaves the game directory."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

from sptmod.core.change import Step, apply_change
from sptmod.core.errors import ConflictError
from sptmod.core.game_dir import GameLayout
from sptmod.core.models import (
    ACTIVE_STATES,
    TRAILER_MOD,
    TRAILER_MOD_STATE,
    ModInfo,
    ModState,
)
from sptmod.core.ownership import Ledger, read_ledger, taken_out_at
from sptmod.core.records import MODE_LINKED_FOLDER, TreeEntry
from sptmod.core.repo import Repo
from sptmod.core.services.common import current_mods, owning_mod_dir


@dataclass(frozen=True)
class Removal:
    """Taking one mod out of the game directory.

    ``step`` deletes the files the mod owns, bringing back what they were
    written over; ``runtime_data`` holds the files the mod wrote itself while
    the game ran, which were never recorded and go with it, unless another
    active mod uses the same folder and may have written them.
    """

    step: Step
    runtime_data: list[Path]


def mod_folders(ledger: Ledger, layout: GameLayout, mods: Collection[str]) -> set[Path]:
    """Return the mod folders ``mods`` provide files in, shared ones included."""
    return {
        folder
        for path, layers in ledger.layers.items()
        if any(layer.owner in mods for layer in layers) and (folder := owning_mod_dir(path, layout)) is not None
    }


def plan_removal(repo: Repo, layout: GameLayout, mod: ModInfo, state: ModState) -> Removal:
    """Return what taking ``mod`` out and leaving it in ``state`` changes.

    A file another mod came with just the same is left to that mod.

    Raises:
        ConflictError: files of the mod were overwritten with other content
            since; the message names them and the mods providing them now.
        GitError: git failed.
    """
    ledger = read_ledger(repo, layout)
    shared = ledger.shared(mod.name)
    covered = {path: owner for path, owner in ledger.covered(mod.name).items() if path not in shared}
    if covered:
        verb = "disable" if state == ModState.DISABLED else "remove"
        raise provided_elsewhere(f"cannot {verb} {mod.name}", covered)
    active = {other.name for other in current_mods(repo) if other.state in ACTIVE_STATES}
    folders = mod_folders(ledger, layout, {mod.name}) - mod_folders(ledger, layout, active - {mod.name})
    return Removal(
        step=_removal_step(ledger, ledger.owned(mod.name), mod, state, active),
        runtime_data=[file for folder in sorted(folders) for file in repo.untracked_under(folder)],
    )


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


def remove_leftovers(repo: Repo, layout: GameLayout) -> None:
    """Delete the files of disabled and removed mods that are still in place.

    Older versions brought the files of an earlier version back when an updated
    mod was disabled or removed, where the game kept loading them. Files in a
    folder an active mod uses stay, and nothing is deleted while one of the
    files was edited. They also stay while a mod is active that came after
    them: older versions recorded nowhere that such a mod shares a file.

    Raises:
        ModFileWriteError: a file could not be read or deleted.
        GitError: git failed.
    """
    mods = current_mods(repo)
    inactive = [mod for mod in mods if mod.state not in ACTIVE_STATES]
    if not inactive:
        return
    active = {mod.name for mod in mods if mod.state in ACTIVE_STATES}
    commits = repo.log()
    youngest_active = min(
        (position for position, commit in enumerate(commits) if commit.trailers.get(TRAILER_MOD) in active),
        default=len(commits),
    )
    inactive = [mod for mod in inactive if (taken_out_at(commits, mod.name) or 0) < youngest_active]
    ledger = read_ledger(repo, layout)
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
    if steps and not _any_edited(repo, ledger, [path for step in steps for path in step.changes]):
        apply_change(repo, "removing files of disabled and removed mods", steps)


def _any_edited(repo: Repo, ledger: Ledger, files: Sequence[Path]) -> bool:
    """Return whether one of ``files`` was edited or replaced since it was recorded."""
    modified = set(repo.status().modified)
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
