"""The state a game directory was in when sptmod was set up on it.

It is recorded once, apart from the history of the changes made since, and
holds every file below the managed paths, also of the mods nobody adopted.
"""

import json
import os
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final

from sptmod.core.errors import ConflictError, ModFileWriteError
from sptmod.core.game_dir import (
    BEPINEX_CONFIG_DIR,
    BEPINEX_CORE_DIR,
    BEPINEX_DIR,
    DOTNET_DIR,
    UNITY_LIBS_DIR,
    GameLayout,
)
from sptmod.core.models import TRAILER_MOD_SOURCE, TRAILER_SPT_VERSION, CommitInfo
from sptmod.core.records import Tree, is_readable, is_recordable
from sptmod.core.repo import Repo
from sptmod.core.services.common import mod_entry_of, mod_prefixes

SPT_VERSION_TRAILER: Final = TRAILER_SPT_VERSION
# The files and folders of mods that could not be read at setup, so only their
# names are known.
_UNREADABLE_TRAILER: Final = "Unreadable-Files"
# Says that the prepatchers of server mods and the other files new in SPT 5 were
# looked for as well.
_PATCHERS_TRAILER: Final = "Server-Patchers"
_WHITELIST_FILE: Final = Path(".gitignore")


@dataclass(frozen=True)
class Introduction:
    """What was recorded at setup.

    ``unreadable`` names the files and folders of mods that were there and
    could not be read, so what they hold is not part of ``files``.
    ``knows_spt5`` says whether the files new in SPT 5 and the prepatchers of
    server mods would be part of it, which they are only since sptmod knows them.
    """

    date: datetime
    spt_version: str
    files: Tree
    unreadable: list[Path]
    knows_spt5: bool


def record_introduction(
    repo: Repo, layout: GameLayout, version: str, present: Sequence[Path], closed: Sequence[Path]
) -> Tree:
    """Record the files ``present`` as the state at setup and return them all.

    Files of mods that cannot be read and the folders ``closed`` are noted by
    name only. A whitelist sptmod wrote itself is returned, but was not there
    before.

    Raises:
        ModFileWriteError: a profile, a setting or a file of SPT cannot be
            read; the message names it.
        GitError: git failed.
    """
    recordable = [file for file in present if is_recordable(file)]
    unreadable = {
        file for file in recordable if mod_entry_of(file, layout) is not None and not is_readable(layout.root / file)
    }
    files = repo.store_files([file for file in recordable if file not in unreadable])
    unreadable.update(closed)
    found = {file: entry for file, entry in files.items() if file != _WHITELIST_FILE or not repo.has_own_whitelist()}
    trailers = {SPT_VERSION_TRAILER: version}
    if layout.is_il2cpp:
        trailers[_PATCHERS_TRAILER] = "recorded"
    if unreadable:
        trailers[_UNREADABLE_TRAILER] = json.dumps(sorted(file.as_posix() for file in unreadable))
    repo.keep_introduction(
        repo.commit_tree(repo.write_tree("", found), "", "setup: state of the game folder", trailers)
    )
    return files


def read_introduction(repo: Repo) -> Introduction | None:
    """Return the state at setup, or ``None`` when an older version set the folder up.

    Raises:
        GitError: git failed.
    """
    info = repo.introduction() if repo.head() else None
    return None if info is None else _introduction_in(repo, info)


def _introduction_in(repo: Repo, info: CommitInfo) -> Introduction:
    unreadable: list[str] = json.loads(info.trailers.get(_UNREADABLE_TRAILER, "[]"))
    return Introduction(
        date=info.date,
        spt_version=info.trailers.get(SPT_VERSION_TRAILER, ""),
        files=repo.tree(info.hash),
        unreadable=[Path(name) for name in unreadable],
        knows_spt5=_PATCHERS_TRAILER in info.trailers,
    )


def is_within(file: Path, places: Collection[Path]) -> bool:
    """Return whether ``file`` is one of ``places`` or lies in one."""
    return bool(places) and (file in places or any(folder in places for folder in file.parents))


def files_left_alone(repo: Repo, layout: GameLayout, commits: Sequence[CommitInfo]) -> set[Path]:
    """Return the mod files that were there at setup and were never adopted.

    A folder that could not be opened stands for everything in it. ``commits``
    is the history as it is now.

    Raises:
        GitError: git failed.
    """
    info = repo.introduction() if commits else None
    if info is None:
        return set()
    introduction = _introduction_in(repo, info)
    adopted = {Path(source) for commit in commits if (source := commit.trailers.get(TRAILER_MOD_SOURCE))}
    return {
        file
        for file in (*introduction.files, *introduction.unreadable)
        if (entry := mod_entry_of(file, layout)) is not None and entry not in adopted
    }


def find_closed_folders(layout: GameLayout) -> list[Path]:
    """Return the folders of mods that cannot be opened.

    Everything else below the managed paths has to be visible.

    Raises:
        ConflictError: a managed folder is a link, or holds a history of its
            own.
        ModFileWriteError: another folder cannot be opened.
    """
    listed = (layout.runtime_dir, BEPINEX_DIR, layout.profiles_dir, *mod_prefixes(layout))
    searched = (layout.spt_data_dir, BEPINEX_CORE_DIR, BEPINEX_CONFIG_DIR)
    if layout.is_il2cpp:
        searched = (*searched, DOTNET_DIR, UNITY_LIBS_DIR)
    for folder in (*listed, *searched, layout.mods_dir.parent):
        if (layout.root / folder).is_symlink() or (layout.root / folder).is_junction():
            raise ConflictError(
                f"{folder.as_posix()} is a link to another place, and sptmod can "
                f"only look after files in the game folder itself. Put the "
                f"folder back in place of the link and try again."
            )
        if os.path.lexists(layout.root / folder / ".git"):
            raise ConflictError(
                f"{folder.as_posix()} keeps a history of its own in the folder "
                f".git, which sptmod would hide or damage. Move that .git folder "
                f"somewhere else and try again."
            )
    for folder in listed:
        for _ in os.walk(layout.root / folder, onerror=_refuse_unopened):
            break
    for folder in searched:
        for _ in os.walk(layout.root / folder, onerror=_refuse_unopened):
            pass
    return closed_below(layout.root, mod_prefixes(layout))


def closed_below(root: Path, folders: Iterable[Path]) -> list[Path]:
    """Return the folders at or below ``folders`` of ``root`` that cannot be opened."""
    closed: list[OSError] = []
    for folder in folders:
        for _ in os.walk(root / folder, onerror=closed.append):
            pass
    return [Path(error.filename).relative_to(root) for error in closed if not isinstance(error, FileNotFoundError)]


def _refuse_unopened(error: OSError) -> None:
    if not isinstance(error, FileNotFoundError):
        raise ModFileWriteError(
            f"{error.filename} cannot be opened, so the state of the game folder "
            f"cannot be recorded completely. Make the folder readable and try again."
        ) from error
