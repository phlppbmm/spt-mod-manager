"""Changing the files of the game directory as one switch.

An operation first prepares everything it wants to end up with inside the
repository, where nobody sees it, and then switches the game directory over.
A marker says which switch is under way, so a switch that failed or was killed
halfway is undone completely -- at once, or by :func:`recover` the next time
anything takes the lock of the game directory.
"""

import json
import os
import re
import shutil
import stat
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Final

from sptmod.core.durable import flush
from sptmod.core.errors import (
    ConflictError,
    ModFileWriteError,
    SptmodError,
    SptReleaseWriteError,
)
from sptmod.core.game_dir import (
    BEPINEX_CONFIG_DIR,
    BEPINEX_DIR,
    PLUGINS_DIR,
    GameLayout,
    detect_layout,
    ensure_game_not_running,
)
from sptmod.core.ownership import Ledger
from sptmod.core.records import (
    MODE_FILE,
    MODE_LINKED_FOLDER,
    MODE_PROGRAM,
    Tree,
    TreeChanges,
    TreeEntry,
    ensure_reachable,
    ensure_recordable,
)
from sptmod.core.repo import Repo

_MARKER_NAME: Final = "operation.json"
_STAGED_DIR_NAME: Final = "staged"
_MOVED_DIR_NAME: Final = "moved"
_KEPT_NAME: Final = re.compile(r".+\.kept\d*")

# Leading bytes of the files Linux runs or maps as program code: a native
# binary or shared library (ELF) and a script naming its interpreter (shebang).
_PROGRAM_MAGIC: Final[tuple[bytes, ...]] = (b"\x7fELF", b"#!")
_EXECUTE_BITS: Final = 0o111


@dataclass(frozen=True)
class Step:
    """One commit of a change: its text and the files it changes.

    A path mapped to ``None`` is deleted. The changes apply to the state the
    step before left.
    """

    message: str
    trailers: Mapping[str, str] = field(default_factory=dict[str, str])
    changes: TreeChanges = field(default_factory=dict[Path, TreeEntry | None])


@dataclass(frozen=True)
class _Switch:
    """What the marker holds: the state before and the state after a change.

    The trees can hold more than the commits: files that were never recorded
    but are overwritten or deleted are part of the tree before. ``moved`` names
    files an older version moved out of the way, because nobody can read them;
    they are put back when its change is undone. An empty ``after_tree`` stands
    for a state nobody knows any more.
    """

    operation: str
    before_commit: str
    after_commit: str
    before_tree: str
    after_tree: str
    moved: list[str] = field(default_factory=list[str])


@dataclass
class _Findings:
    """What the player has to know about a change that was undone.

    ``kept`` are the new names of files written since, ``links`` folders nothing
    was put back in, and ``lost`` the files whose recorded content is damaged.
    """

    kept: list[Path] = field(default_factory=list[Path])
    links: list[Path] = field(default_factory=list[Path])
    lost: list[Path] = field(default_factory=list[Path])


class _StoppedError(Exception):
    """The system refused to write or delete ``path``."""

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(reason)
        self.path = path
        self.reason = reason


def record_files(repo: Repo, sources: Mapping[Path, Path]) -> Tree:
    """Store the files ``sources`` holds per target path and return their entries.

    A file comes out executable when its source is, when the file it replaces
    is, or when its content is an ELF binary or shared library or a shebang
    script: archives often carry no executable bit, and content says reliably
    what Linux runs, while a name such as ``SPT.Server.Linux`` or ``*.so`` does
    not.

    Raises:
        GitError: a name cannot be recorded, a file could not be stored, or git
            failed.
    """
    for target in sources:
        ensure_recordable(target)
    ensure_reachable(repo.path, sources)
    blobs = repo.hash_files([source.absolute() for source in sources.values()])
    return {
        target: TreeEntry(
            mode=MODE_PROGRAM if _is_program(source) or _is_executable(repo.path / target) else MODE_FILE,
            blob=blob,
        )
        for (target, source), blob in zip(sources.items(), blobs, strict=True)
    }


def _is_program(source: Path) -> bool:
    if _is_executable(source):
        return True
    with source.open("rb") as handle:
        return handle.read(len(_PROGRAM_MAGIC[0])).startswith(_PROGRAM_MAGIC)


def _is_executable(file: Path) -> bool:
    return file.is_file() and bool(file.stat().st_mode & _EXECUTE_BITS)


def store_steps(repo: Repo, head: str, steps: Sequence[Step]) -> list[str]:
    """Store ``steps`` on top of the commit ``head``, empty for none, and return them.

    Nothing points at them yet, so nobody sees them.

    Raises:
        GitError: git failed.
    """
    commits: list[str] = []
    for step in steps:
        parent = commits[-1] if commits else head
        tree = repo.write_tree(parent, step.changes)
        commits.append(repo.commit_tree(tree, parent, step.message, step.trailers))
    return commits


def apply_change(
    repo: Repo,
    operation: str,
    steps: Sequence[Step],
    *,
    discard: Sequence[Path] = (),
    unrecorded: Tree | None = None,
    emptied: Sequence[Path] = (),
    present: Ledger | None = None,
    write_error: type[ModFileWriteError | SptReleaseWriteError] = ModFileWriteError,
    subject: str = "mod files",
) -> list[str]:
    """Switch the game directory to the state after ``steps``, or not at all.

    The caller holds the lock of the game directory and has secured what the
    player changed. Every step becomes one commit; the hashes are returned in
    order.

    Args:
        repo: The repository of the game directory.
        operation: The plain-language description of the work.
        steps: The commits to make, each on top of the one before.
        discard: Files that were never recorded and go with this change.
        unrecorded: Files to put in place without recording them.
        emptied: Folders that go with this change, as far as they are empty.
        present: The newest recorded state, when the caller has read it since
            it took the lock and nothing was recorded after that.
        write_error: The error a file that cannot be written is reported as.
        subject: What the files are called in that error.

    Raises:
        ConflictError: a file to change is a folder an older version recorded
            as a link only, which could not be brought back, or lies in a
            folder that is a link to another place.
        ModFileWriteError: a file could not be read, written or deleted; the
            previous files are back in place. ``SptReleaseWriteError`` where
            ``write_error`` says so.
        GitError: git failed; the previous files are in place.
    """
    head = present.commit if present else repo.head()
    before = present.tree if present else repo.tree(head)
    after = state_after(before, steps)
    commits = store_steps(repo, head, steps)
    tree = commits[-1]
    if unrecorded:
        after.update(unrecorded)
        tree = repo.write_tree(tree, unrecorded)
    changed_since = set(repo.modified())
    touched = sorted(
        {*_differences(before, after), *(path for step in steps for path in step.changes if path in changed_since)}
    )
    _refuse_linked_folders(touched, before, after)
    # A link the change itself takes away is gone before anything is written there.
    going = {*touched, *discard}.difference(after)
    if behind := set(_links_above(repo.path, [*touched, *discard])) - going:
        raise ConflictError(
            f"{min(behind).as_posix()} is a link to another place, and sptmod changes nothing "
            f"there. Put a real folder in its place and try again."
        )

    unsaved = [path for path in sorted({*touched, *discard}) if path not in before or path in changed_since]
    on_disk = repo.store_files(unsaved)
    switch = _Switch(
        operation=operation,
        before_commit=head,
        after_commit=commits[-1],
        before_tree=_secured(
            repo, head, {path: on_disk.get(path) for path in unsaved if path in before or path in on_disk}
        ),
        after_tree=tree,
    )
    written = [path for path in touched if path in after and on_disk.get(path) != after[path]]
    # Sorted, a link goes before anything that is reached through it.
    deleted = sorted({path for path in (*touched, *on_disk) if path not in after})
    try:
        staged = _stage(repo, switch.after_tree, written)
        _write_marker(repo, switch)
        flush(repo.path)
        _delete(repo.path, deleted)
        _place(repo.path, staged, written)
        # A folder that was in use a moment ago may go by now.
        _prune(repo.path, deleted)
        repo.move_head(switch.after_commit)
    except BaseException as error:
        found = _Findings()
        restored = _try_roll_back(repo, switch, found)
        if isinstance(error, (OSError, _StoppedError)):
            raise write_error(_stopped_message(subject, error, restored) + _notes(found)) from error
        if _notes(found):
            raise write_error(f"The change ({operation}) was interrupted.{_notes(found)}") from error
        raise
    _remove_empty(repo.path, emptied)
    _clear(repo)
    repo.tidy()
    return commits


def _secured(repo: Repo, head: str, unsaved: TreeChanges) -> str:
    """Return the state ``head`` with ``unsaved``, which is ``head`` itself without any."""
    return repo.write_tree(head, unsaved) if unsaved else head


def state_after(before: Tree, steps: Sequence[Step]) -> Tree:
    """Return the files there are once ``steps`` changed the ones of ``before``."""
    after: dict[Path, TreeEntry | None] = dict(before)
    for step in steps:
        after.update(step.changes)
    return {path: entry for path, entry in after.items() if entry is not None}


def interrupted(root: Path) -> bool:
    """Return whether a change of the game directory ``root`` is unfinished."""
    return (root / ".git" / "sptmod" / _MARKER_NAME).is_file()


def recover(repo: Repo) -> None:
    """Finish or undo a change that was killed halfway and clean up after it.

    Runs with the lock of the game directory held, before anything else looks
    at its files. A file somebody wrote since stays, or is kept under another
    name where the old one comes back.

    Raises:
        GameRunningError: a change is unfinished while the server or the game
            is running; nothing is touched then.
        ModFileWriteError: a file could not be put back, or what was under way
            cannot be read; the next call tries again. Also when everything is
            settled but the player has to know something about it, such as files
            that were renamed or damaged data; the next call works.
        GitError: git failed.
    """
    marked = _read_marker(repo)
    if marked is None and not repo.is_ours():
        # Somebody else's repository; setup refuses it and must not touch it.
        return
    try:
        _delete_emptied_contents(repo)
    except OSError as error:
        raise _not_undone_yet("The last change", error) from error
    is_lost = has_lost_head(repo)
    if marked is not None or is_lost:
        ensure_game_not_running()
    repo.clear_stale_locks()
    repo.write_attributes()
    switch = _to_undo(repo, marked, is_lost=is_lost)
    if switch is None:
        _clear(repo)
        repo.drop_staged_changes()
        return
    change = f"The last change ({switch.operation})" if switch.operation else "The last change"
    is_finished = marked is None or marked.before_commit not in ("", repo.head(), switch.before_commit)
    found = _Findings()
    try:
        _roll_back(
            repo,
            switch,
            found,
            is_exact=marked is not None and switch.before_tree == marked.before_tree,
            left_alone=(detect_layout(repo.path).profiles_dir, BEPINEX_CONFIG_DIR) if is_finished else (),
        )
        if is_lost:
            _replace_lost_head(repo, switch.before_commit)
    except (OSError, _StoppedError) as error:
        raise _not_undone_yet(change, error, _notes(found)) from error
    _clear(repo)
    repo.drop_staged_changes()
    outcome = f"{change} was interrupted and has been undone."
    is_damaged = is_lost or switch != marked
    if is_damaged:
        outcome = (
            "Some of what sptmod had recorded is damaged, as it happens when the power fails. "
            "Your mods are back in the newest state that is still complete."
        )
    if is_damaged or _notes(found):
        raise ModFileWriteError(
            f"{outcome}{_notes(found)} What you wanted to do now was not started; try it again."
        )


def _to_undo(repo: Repo, marked: _Switch | None, *, is_lost: bool) -> _Switch | None:
    """Return the switch to undo, with states that can be read, or ``None`` without any.

    That is ``marked`` itself unless data is damaged. Without a marker that
    belongs to the newest commit there is something to undo only when that
    commit is lost: what it brought, which the index still lists.

    Raises:
        ModFileWriteError: there is nothing left to go back to.
        GitError: git failed.
    """
    if is_lost:
        earlier = [*_earlier_heads(repo), *([marked.before_commit] if marked else [])]
        head = next(filter(repo.is_complete, earlier), "")
        if not head:
            raise ModFileWriteError(
                "Everything sptmod had recorded about this game folder is damaged, as it happens "
                "when the disk fails. Nothing was changed, and your files are as they were."
            )
    elif marked:
        head = repo.head()
    else:
        return None
    if marked is None or marked.before_commit not in ("", repo.head(), head):
        return _Switch("", head, "", head, repo.index_tree()) if is_lost else None
    return replace(
        marked,
        before_commit=head,
        before_tree=next(filter(repo.is_complete, (marked.before_tree, marked.before_commit)), head),
        after_commit=marked.after_commit if repo.is_complete(marked.after_commit) else "",
        after_tree=next(filter(repo.is_complete, (marked.after_tree, marked.after_commit)), ""),
    )


def _delete_emptied_contents(repo: Repo) -> None:
    """Delete what a power cut emptied; git takes such a file for the content and never writes it again.

    Raises:
        OSError: one cannot be deleted.
    """
    for folder in (repo.path / ".git" / "objects").glob("??"):
        with os.scandir(folder) as entries:
            for entry in entries:
                # Git may be packing in the background and delete some itself.
                with suppress(FileNotFoundError):
                    if entry.stat().st_size == 0:
                        os.chmod(entry, stat.S_IRWXU)
                        os.unlink(entry)


def has_lost_head(repo: Repo) -> bool:
    """Return whether the newest commit cannot be read, though there was one.

    Raises:
        GitError: git failed.
    """
    return not repo.is_complete("HEAD") and bool(_earlier_heads(repo) or repo.head())


def _earlier_heads(repo: Repo) -> list[str]:
    """Return the commits that were the newest one at some time, latest first."""
    try:
        log = (repo.path / ".git" / "logs" / "HEAD").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    entries = [line.split(maxsplit=2) for line in reversed(log.splitlines())]
    return [entry[1] for entry in entries if len(entry) > 2]


def _replace_lost_head(repo: Repo, commit: str) -> None:
    """Make ``commit`` the newest one; git itself refuses that while the file naming the lost one is empty."""
    git_dir = repo.path / ".git"
    (git_dir / (git_dir / "HEAD").read_text(encoding="utf-8").removeprefix("ref: ").strip()).unlink(missing_ok=True)
    repo.move_head(commit)


def _not_undone_yet(change: str, error: OSError | _StoppedError, notes: str = "") -> ModFileWriteError:
    return ModFileWriteError(
        f"{change} was interrupted and could not be undone yet: {_reason(error)}. "
        f"Close every program that uses the game folder and try again.{notes}"
    )


def _notes(found: _Findings) -> str:
    """Return ``found`` as sentences for the player, empty without any."""
    sentences = (
        ("What was written there since is kept as", found.kept),
        ("Nothing was put back in these folders, because they are links to another place", found.links),
        ("These files could not be brought back, because their recorded content is damaged", found.lost),
    )
    return "".join(f" {text}: {', '.join(path.as_posix() for path in paths)}." for text, paths in sentences if paths)


def _differences(before: Tree, after: Tree) -> list[Path]:
    """Return the paths that differ between two trees, sorted."""
    return sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))


def _refuse_linked_folders(touched: Sequence[Path], *trees: Tree) -> None:
    for path in touched:
        for tree in trees:
            if path in tree and tree[path].mode == MODE_LINKED_FOLDER:
                raise ConflictError(
                    f"cannot change {path.as_posix()}: an older version of sptmod "
                    f"recorded only a link to this folder and none of its files, "
                    f"so it could not be brought back"
                )


def _links_above(root: Path, paths: Sequence[Path]) -> list[Path]:
    """Return the folders below ``root`` that ``paths`` lie in and that are links, sorted."""
    folders = {folder for path in paths for folder in path.parents} - {Path(".")}
    return sorted(folder for folder in folders if (root / folder).is_symlink() or (root / folder).is_junction())


def _stage(repo: Repo, tree: str, paths: Sequence[Path]) -> Path:
    """Write the files ``paths`` of ``tree`` next to the game files, unseen and safe from a power cut."""
    staged = repo.scratch_dir() / _STAGED_DIR_NAME
    if staged.exists():
        shutil.rmtree(staged)
    staged.mkdir()
    repo.checkout(tree, paths, staged)
    flush(repo.path, [staged / path for path in paths])
    return staged


def _delete(root: Path, paths: Sequence[Path]) -> None:
    """Delete the files ``paths`` below ``root`` and the folders that leaves empty.

    Raises:
        _StoppedError: a file could not be deleted.
    """
    for path in paths:
        try:
            (root / path).unlink(missing_ok=True)
        except NotADirectoryError:
            continue
        except OSError as error:
            raise _StoppedError(path, _reason(error)) from error
    _prune(root, paths)


def _prune(root: Path, paths: Sequence[Path]) -> None:
    """Remove the folders of ``paths`` that are empty, as far as the system lets."""
    kept = _kept_folders(detect_layout(root))
    for parent in sorted({path.parent for path in paths}, reverse=True):
        with suppress(OSError):
            _prune_empty(root, parent, kept)


def _remove_empty(root: Path, folders: Sequence[Path]) -> None:
    """Remove ``folders`` and every folder in them without a file, as far as the system lets."""
    for folder in folders:
        for place, _, _ in os.walk(root / folder, topdown=False):
            with suppress(OSError):
                os.rmdir(place)


def _kept_folders(layout: GameLayout) -> frozenset[Path]:
    """Return the folders that stay even when they are empty."""
    return frozenset(
        {
            Path("."),
            layout.runtime_dir,
            layout.mods_dir.parent,
            layout.mods_dir,
            layout.profiles_dir,
            BEPINEX_DIR,
            PLUGINS_DIR,
            BEPINEX_DIR / "patchers",
            BEPINEX_CONFIG_DIR,
        }
    )


def _prune_empty(root: Path, folder: Path, kept: frozenset[Path]) -> None:
    while folder not in kept:
        if (root / folder).is_dir():
            if any((root / folder).iterdir()):
                return
            (root / folder).rmdir()
        folder = folder.parent


def _place(root: Path, staged: Path, paths: Sequence[Path]) -> None:
    """Move the staged files ``paths`` into ``root``, replacing what is there.

    Raises:
        _StoppedError: a file could not be written.
    """
    for path in paths:
        _move(path, staged, root)


def _keep_permissions(present: Path, coming: Path) -> None:
    if present.is_symlink() or coming.is_symlink() or not present.is_file():
        return
    old, new = (stat.S_IMODE(file.stat().st_mode) for file in (present, coming))
    readers = old & (stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    wanted = (old & ~_EXECUTE_BITS) | (readers >> 2 if new & stat.S_IXUSR else 0)
    if wanted != new:
        coming.chmod(wanted)


def _move(path: Path, source: Path, target: Path) -> None:
    """Move the file ``path`` from below ``source`` to below ``target``.

    Where it replaces another one it gets the permissions of that; whether it
    may be run is decided by what was recorded.

    Raises:
        _StoppedError: the file could not be moved.
    """
    try:
        (target / path).parent.mkdir(parents=True, exist_ok=True)
        _keep_permissions(target / path, source / path)
        os.replace(source / path, target / path)
    except OSError as error:
        raise _StoppedError(path, _reason(error)) from error


def _moved_dir(repo: Repo) -> Path:
    return repo.scratch_dir() / _MOVED_DIR_NAME


def _roll_back(
    repo: Repo, switch: _Switch, found: _Findings, *, is_exact: bool = True, left_alone: Sequence[Path] = ()
) -> None:
    """Undo ``switch`` and add to ``found`` what the player has to know.

    A file the switch wrote is only touched while it holds what the switch put
    there, so progress made since stays. A file the switch deleted comes back
    in any case, except for a profile the game has written anew. What somebody
    else put in its place is renamed. Calling this again after it stopped
    halfway continues where it left off. Nothing is put back behind a link, and
    a file whose recorded content is damaged stays as it is.

    Unless the state before ``is_exact``, it does not know everything the player
    had done, so nothing is deleted or replaced but renamed as well. What is in
    the folders ``left_alone`` stays as it is.
    """
    before = repo.tree(switch.before_tree)
    after = repo.tree(switch.after_tree) if switch.after_tree else {}
    touched = [
        path for path in _differences(before, after) if not any(path.is_relative_to(folder) for folder in left_alone)
    ]
    moved = [
        file.relative_to(_moved_dir(repo))
        for file in _moved_dir(repo).rglob("*")
        if file.is_symlink() or not file.is_dir()
    ]
    on_disk = repo.store_files([*touched, *moved], store=False)
    profiles = detect_layout(repo.path).profiles_dir
    switched = {
        path
        for path in touched
        if _content(on_disk, path) == _content(after, path)
        or (path not in after and path.parent != profiles)
    }
    added = [path for path in touched if path not in before]
    unwanted = [path for path in added if path in switched]
    if is_exact:
        _delete(repo.path, unwanted)
    else:
        for path in unwanted:
            _move_aside(repo.path, path, found.kept)
    _prune(repo.path, added)
    restored = [path for path in touched if path in switched and path in before and on_disk.get(path) != before[path]]
    found.links.extend(_links_above(repo.path, [*restored, *moved]))
    restored = [path for path in restored if not set(found.links).intersection(path.parents)]
    moved = [path for path in moved if not set(found.links).intersection(path.parents)]
    damaged = repo.missing_contents({before[path].blob for path in restored})
    found.lost.extend(path for path in restored if before[path].blob in damaged)
    restored = [path for path in restored if before[path].blob not in damaged]
    staged = _stage(repo, switch.before_tree, restored)
    for path in sorted({*restored, *moved}):
        replaceable = {_content(before, path), _content(after if is_exact else before, path)}
        if path in on_disk and _content(on_disk, path) not in replaceable:
            _move_aside(repo.path, path, found.kept)
        _make_room(repo.path, path, found.kept)
    _place(repo.path, staged, restored)
    _place(repo.path, _moved_dir(repo), moved)
    _prune(repo.path, added)


def _try_roll_back(repo: Repo, switch: _Switch, found: _Findings) -> bool:
    """Undo ``switch``, unless its commit is in place already, and report whether that worked.

    When it did not, the marker stays and the next operation tries again.
    """
    try:
        if repo.head() != switch.after_commit:
            _roll_back(repo, switch, found)
        _clear(repo)
        repo.drop_staged_changes()
    except (OSError, SptmodError, _StoppedError):
        return False
    return True


def _content(tree: Tree, path: Path) -> str:
    """Return the content hash of ``path``, empty when there is no such file."""
    return tree[path].blob if path in tree else ""


def _make_room(root: Path, path: Path, kept: list[Path]) -> None:
    """Move aside what keeps the file ``path`` from coming back below ``root``.

    That is a file where one of its folders has to be, or a folder where the
    file itself has to be.
    """
    for folder in reversed(path.parents):
        if os.path.lexists(root / folder) and not (root / folder).is_dir():
            _move_aside(root, folder, kept)
    if (root / path).is_dir() and not (root / path).is_symlink():
        with suppress(OSError):
            (root / path).rmdir()
            return
        _move_aside(root, path, kept)


def _move_aside(root: Path, path: Path, kept: list[Path]) -> None:
    """Rename ``path``, which is nobody's to delete, to a free name next to it and add that to ``kept``."""
    name = free_name(path, lambda place: os.path.lexists(root / place))
    (root / path).rename(root / name)
    kept.append(name)


def free_name(path: Path, is_taken: Callable[[Path], bool]) -> Path:
    """Return the first name next to ``path`` for keeping it that is not taken."""
    name = path.with_name(f"{path.name}.kept")
    number = 2
    while is_taken(name):
        name = path.with_name(f"{path.name}.kept{number}")
        number += 1
    return name


def is_kept_aside(path: Path) -> bool:
    """Return whether ``path`` has a name :func:`free_name` gives, or lies in such a folder."""
    return any(_KEPT_NAME.fullmatch(part) for part in path.parts)


def _write_marker(repo: Repo, switch: _Switch) -> None:
    marker = repo.scratch_dir() / _MARKER_NAME
    draft = marker.with_suffix(".tmp")
    with draft.open("w", encoding="utf-8") as handle:
        json.dump(asdict(switch), handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(draft, marker)


def _read_marker(repo: Repo) -> _Switch | None:
    """Return the unfinished switch, one without any state for a damaged marker, or ``None``.

    Raises:
        ModFileWriteError: the marker is there and the system refuses to open it.
    """
    if not interrupted(repo.path):
        return None
    marker = repo.scratch_dir() / _MARKER_NAME
    try:
        content = marker.read_bytes()
    except OSError as error:
        raise _not_undone_yet("The last change", error) from error
    try:
        return _Switch(**json.loads(content))
    except (ValueError, TypeError):
        return _Switch("", "", "", "", "")


def _clear(repo: Repo) -> None:
    """Remove the marker first, then everything else that was prepared."""
    scratch = repo.path / ".git" / "sptmod"
    with suppress(OSError):
        if interrupted(repo.path):
            flush(repo.path)
            (scratch / _MARKER_NAME).unlink()
            flush(repo.path)
        shutil.rmtree(scratch, ignore_errors=True)


def _reason(error: OSError | _StoppedError) -> str:
    """Return what the system said, without the path it said it about."""
    if isinstance(error, _StoppedError):
        return error.reason
    return error.strerror or str(error)


def _stopped_message(subject: str, error: OSError | _StoppedError, restored: bool) -> str:
    outcome = (
        "your previous files are back"
        if restored
        else "your previous files come back with the next thing you do in sptmod"
    )
    place = f" at {error.path.as_posix()}" if isinstance(error, _StoppedError) else ""
    return f"The {subject} could not be written: {_reason(error)}. The change stopped{place}; {outcome}."
