"""Files the player or the game created in a mod's folder: how they come back.

Nobody recorded them, so taking a mod out keeps them in a step of its own, and
the removal names them. They belong to their folder and come back as they were,
without being recorded, with the next mod put in that uses it.
"""

import os.path
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Final

from sptmod.core.change import Step, free_name, state_after
from sptmod.core.game_dir import GameLayout
from sptmod.core.models import TRAILER_MOD, TRAILER_MOD_RETURNED_FILES, Conflict
from sptmod.core.ownership import Ledger, file_list, still_kept
from sptmod.core.records import Tree, TreeEntry, folded, is_readable
from sptmod.core.repo import Repo
from sptmod.core.services.common import owning_mod_dir
from sptmod.core.services.removal import Removal

_MOST_NAMED: Final = 5


@dataclass(frozen=True)
class ComingBack:
    """The kept files that return when a mod is put in.

    ``steps`` are the ones putting it in, the last naming the files that are
    back, and ``unrecorded`` is what to put in place without recording it.
    ``still_kept`` are the files of this mod that have no folder to go to.
    """

    steps: Sequence[Step]
    unrecorded: Tree = field(default_factory=dict[Path, TreeEntry])
    still_kept: list[Path] = field(default_factory=list[Path])


def plan_return(
    repo: Repo,
    layout: GameLayout,
    ledger: Ledger,
    mod: str,
    steps: Sequence[Step],
    removal: Removal | None = None,
) -> ComingBack:
    """Work out which kept files come back when ``steps`` put ``mod`` in, and where.

    ``steps`` end with the files of ``mod`` itself and include the ones of
    ``removal``, which takes out the build it replaces. Files belong to their
    folder: they come back when ``mod`` itself uses it, in any casing,
    whichever mod they were kept with. Folders of other mods stay untouched,
    and in a folder nobody uses they would pass for a mod copied in by hand.
    What is at their place by then, in any casing, stays: a kept file of other
    content gets a free name next to it, and so do older versions of a file.

    Raises:
        GitError: git failed.
    """
    earlier = still_kept(ledger.commits)
    now = removal.kept if removal else {}
    if not earlier and not now:
        return ComingBack(steps)
    replaced = removal.steps[-1].trailers[TRAILER_MOD] if removal else mod
    used = {
        folder
        for file, entry in steps[-1].changes.items()
        if entry is not None and (folder := owning_mod_dir(file, layout)) is not None
    }
    after = {
        file: entry for file, entry in state_after(ledger.tree, steps).items() if owning_mod_dir(file, layout) in used
    }
    changed = {file for step in steps for file in step.changes}
    unknown = [file for file in repo.everything_untracked_under(*sorted(used)) if file not in changed]
    present = {folded(file) for file in (*after, *unknown)}
    back: dict[Path, Path] = {}
    for file in {*now, *(file for _, files in earlier for file in files)}:
        place = _respelled(file, owning_mod_dir(file, layout), used)
        if place and not any(folded(top) in present or (repo.path / top).is_junction() for top in place.parents):
            back[file] = place
    own = {
        *now,
        *(file for commit, files in earlier if commit.trailers[TRAILER_MOD] in (mod, replaced) for file in files),
    }
    left_out = sorted(own - back.keys())
    if not back:
        return ComingBack(steps, still_kept=left_out)

    versions = [[(back[file], now[file]) for file in sorted(now.keys() & back.keys())]]
    for commit, files in earlier:
        if returning := sorted(files & back.keys()):
            tree = repo.tree(f"{commit.hash}^")
            versions.append([(back[file], tree[file]) for file in returning])
    last = replace(steps[-1], trailers={**steps[-1].trailers, TRAILER_MOD_RETURNED_FILES: file_list(back)})
    return ComingBack([*steps[:-1], last], _placed(repo, versions, after, unknown), left_out)


def _respelled(file: Path, folder: Path | None, used: Collection[Path]) -> Path | None:
    """Return ``file`` of the mod folder ``folder`` as one of the folders ``used`` spells it, if any does."""
    if folder is None or folder in used:
        return folder and file
    home = next((other for other in sorted(used) if folded(other) == folded(folder)), None)
    return home and home / file.relative_to(folder)


def _placed(
    repo: Repo, versions: Sequence[Sequence[tuple[Path, TreeEntry]]], after: Tree, unknown: Sequence[Path]
) -> Tree:
    """Return the kept files by the names they get next to ``after`` and the ``unknown`` ones.

    ``versions`` are the files kept at one time each, newest first. Content
    that is there under that name already is left out.
    """
    places = [file for kept in versions for file, _ in kept]
    names = {folded(file) for file in places}
    there = after | repo.store_files(
        [file for file in unknown if folded(file) in names and is_readable(repo.path / file)], store=False
    )
    known = {(folded(file), entry.blob) for file, entry in there.items()}
    taken = {folded(file) for file in (*after, *unknown)} | _folders_of((*after, *unknown))
    claimed = taken | names | _folders_of(places)
    unrecorded: Tree = {}

    def is_claimed(path: Path) -> bool:
        return folded(path) in claimed or os.path.lexists(repo.path / path)

    for kept in versions:
        for file, entry in kept:
            if (folded(file), entry.blob) in known:
                continue
            place = file
            if folded(file) in taken or file in unrecorded or (repo.path / file).is_dir():
                place = free_name(file, is_claimed)
                claimed.add(folded(place))
            unrecorded[place] = entry
        # Only names of one time can differ in nothing but casing.
        taken.update(folded(file) for file, _ in kept)
        known.update((folded(file), entry.blob) for file, entry in kept)
    return unrecorded


def _folders_of(files: Iterable[Path]) -> set[str]:
    return {folded(folder) for file in files for folder in file.parents}


def report_not_put_back(mod: str, files: Sequence[Path]) -> list[Conflict]:
    """Return the warning of an install that leaves the kept ``files`` out, if there are any."""
    if not files:
        return []
    return [Conflict(kind="untracked-file", severity="warning", message=not_put_back_message(files), mod=mod)]


def kept_message(files: Sequence[Path], way_back: str) -> str:
    """Say that ``files`` are kept and that doing ``way_back`` brings them back."""
    are, come = ("is", "comes") if len(files) == 1 else ("are", "come")
    return (
        f"{_counted(files)} you or the game created in its folder {are} kept and "
        f"{come} back when you {way_back} it again: {_named(files)}"
    )


def not_put_back_message(files: Sequence[Path]) -> str:
    """Say that ``files`` are kept but not in the game folder."""
    are, were, their = ("is", "was", "its") if len(files) == 1 else ("are", "were", "their")
    return (
        f"{_counted(files)} you or the game created {are} still kept but {were} not put "
        f"back, because {their} folder is not there any more: {_named(files)}"
    )


def _counted(files: Sequence[Path]) -> str:
    return f"{len(files)} file" if len(files) == 1 else f"{len(files)} files"


def _named(files: Sequence[Path]) -> str:
    more = len(files) - _MOST_NAMED
    return ", ".join(file.as_posix() for file in files[:_MOST_NAMED]) + (f" and {more} more" if more > 0 else "")
