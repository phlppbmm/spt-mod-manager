"""Undoing the last change of the SPT version.

The youngest change of the server executable is the one an undo takes back, no
matter whether sptmod put that version in place or only recorded it. When going
back would not give a whole SPT of one version, the undo is refused instead of
reaching for an older change.
"""

import tempfile
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from itertools import chain
from pathlib import Path
from typing import Final

from sptmod.core.change import Step, apply_change, interrupted, is_kept_aside
from sptmod.core.errors import GitError, SptReleaseWriteError
from sptmod.core.game_dir import (
    LOADER_CONFIG_FILE,
    GameLayout,
    detect_layout,
    is_game_program_path,
    read_core_json_version,
    read_pe_file_version,
    read_stored_version,
    resolve_spt_version,
    store_spt_version,
)
from sptmod.core.records import Tree, TreeEntry
from sptmod.core.repo import Repo
from sptmod.core.services.common import GAME_FILES_SNAPSHOT
from sptmod.core.services.spt import OTHER_GENERATION, SPT_COMMIT_PREFIX, SptApplyResult
from sptmod.core.services.state import ensure_installable
from sptmod.core.sptrelease.apply import is_of_other_generation, missing_parts
from sptmod.core.workspace import game_lock, staging_dir

# How the subject of a commit that takes another one back starts.
UNDO_SUBJECT_PREFIX: Final = 'Revert "'
# The trailer naming the commit an undo took back; several can share a subject.
UNDO_TRAILER: Final = "Undoes"
NOTHING_TO_UNDO: Final = "There is no SPT version change to undo."

# How long before a change of the server files of the same update may have
# been recorded.
_UPDATE_DURATION: Final = timedelta(days=1)
_MAX_NAMED_FILES: Final = 5


@dataclass(frozen=True)
class SptUndoPlan:
    """What :func:`revert_spt_update` would take back right now.

    ``from_version`` is the installed SPT version and ``to_version`` the one
    the installation goes back to, each empty when it cannot be read. ``date``
    is when the change was recorded, and ``None`` for an update made outside
    sptmod that is only secured when it is undone. With nothing to undo
    ``available`` is false and ``reason`` says so in plain words.
    """

    available: bool
    from_version: str = ""
    to_version: str = ""
    date: datetime | None = None
    reason: str = ""


@dataclass(frozen=True)
class _Change:
    """One change of the SPT files, recorded or still waiting for it.

    ``commit`` is empty for the one that is waiting; ``previous`` names the
    recorded state before the change.
    """

    subject: str
    commit: str
    previous: str
    date: datetime
    before: Tree
    after: Tree


@dataclass(frozen=True)
class _Undo:
    """What an undo does, or the ``problem`` it is refused with.

    ``in_the_way`` names the files that stand against it.
    """

    change: _Change | None = None
    files: dict[Path, TreeEntry | None] = field(default_factory=dict[Path, TreeEntry | None])
    problem: str = ""
    in_the_way: list[Path] = field(default_factory=list[Path])


def plan_spt_undo(path: Path) -> SptUndoPlan:
    """Report what :func:`revert_spt_update` would take back at ``path``.

    Reads only, and selects the change by the same rules as the undo itself,
    which include an update made outside sptmod that is not secured yet. Files in
    the game folder that belong to nobody are only reported by the undo.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory.
        GitError: git failed.
    """
    layout = detect_layout(path)
    repo = Repo(path)
    undo = _work_out(repo, layout, _pending_change(repo, layout))
    if undo.change is None or undo.problem:
        return SptUndoPlan(available=False, reason=undo.problem)
    return SptUndoPlan(
        available=True,
        from_version=resolve_spt_version(layout, repo) or "",
        to_version=_recorded_version(repo, layout, undo.change.previous),
        date=undo.change.date if undo.change.commit else None,
    )


def revert_spt_update(path: Path) -> SptApplyResult:
    """Undo the last SPT version change in the game directory at ``path``.

    Takes back the youngest change of the SPT program set -- a version put in
    place by :func:`apply_spt_release` or an update made outside sptmod, also
    one that was not secured before this call -- and stores the version the
    restored files name, which is empty when they name none. Only a change of the server executable counts,
    and it is refused when the state before it is no complete SPT or when other
    parts of SPT changed on their own around it. Installed mods keep their
    files, because such a change never contains any.

    Args:
        path: The tracked game directory.

    Returns:
        The version before and after with the commit and its files.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory.
        DirtyTreeError: the game folder holds files sptmod does not manage.
        GameRunningError: the SPT server or client is running.
        OperationInProgressError: another operation holds the game directory.
        SptReleaseWriteError: a file could not be written; nothing has changed.
        GitError: there is no SPT version change to undo, it cannot be undone,
            or git failed.
    """
    layout = detect_layout(path)
    repo = Repo(path)
    with game_lock(path, "going back to the previous SPT version"):
        previous = resolve_spt_version(layout, repo) or ""
        ensure_installable(repo)
        undo = _work_out(repo, layout, None)
        if undo.change is None or undo.problem:
            raise GitError(undo.problem, undo.in_the_way)
        commit_hash = apply_change(
            repo,
            "going back to the previous SPT version",
            [
                Step(
                    message=f'{UNDO_SUBJECT_PREFIX}{undo.change.subject}"',
                    trailers={UNDO_TRAILER: undo.change.commit},
                    changes=undo.files,
                )
            ],
            write_error=SptReleaseWriteError,
            subject="game files",
        )[-1]
        version = _named_version(layout)
        # An answer stored before is about files that are gone.
        if version or read_stored_version(repo):
            store_spt_version(repo, version)
    return SptApplyResult(
        previous_version=previous,
        version=version,
        commit=commit_hash,
        files=repo.show_files(commit_hash),
    )


def _work_out(repo: Repo, layout: GameLayout, pending: _Change | None) -> _Undo:
    """Return how the youngest change of the server is taken back, or why not.

    ``pending`` is what the undo would record first.
    """
    change: _Change | None = None
    current = pending.after if pending else repo.tree("HEAD")
    later: set[Path] = set()
    earlier: list[_Change] = []
    for entry in chain([pending] if pending else [], _recorded_changes(repo)):
        if change is None and not _replaced_servers(layout, entry):
            later.update(_updated_files(layout, entry))
        elif change is None:
            change = entry
        elif change.subject != GAME_FILES_SNAPSHOT or change.date - entry.date > _UPDATE_DURATION:
            # sptmod writes a release whole, so nothing before it belongs to it.
            break
        else:
            earlier.append(entry)
            if _replaced_servers(layout, entry):
                break
    if change is None or not any(program in change.before for program in layout.server_programs):
        return _Undo(problem=NOTHING_TO_UNDO)
    if is_of_other_generation(change.before, layout):
        return _Undo(problem=f"The last SPT change cannot be undone. {OTHER_GENERATION}")
    # A change that only adds server programs brought lost ones back; a new version changes the others too.
    replaced = _replaced_servers(layout, change)
    lost = [] if replaced & change.before.keys() else sorted(path.name for path in replaced)
    missing = [*missing_parts(change.before, layout), *lost]
    if missing:
        return _Undo(
            problem=(
                "The last SPT change cannot be undone, because the state before it "
                f"is no complete SPT. Missing there: {', '.join(missing)}."
            )
        )
    parts = sorted(
        {path for path in later if _blob(change.after, path) != _blob(current, path)}
        | _earlier_parts(layout, change, earlier)
    )
    if parts:
        return _Undo(
            problem=(
                "The last SPT change cannot be undone, because other SPT files "
                "changed separately from it and the versions would be mixed: "
                f"{_named(parts)}."
            ),
            in_the_way=parts,
        )
    return _files_to_restore(change, current)


def _earlier_parts(layout: GameLayout, change: _Change, earlier: list[_Change]) -> set[Path]:
    """Return the files of the update ``change`` completed that were recorded before it.

    ``earlier`` are the changes right before it, youngest first. The last of
    them can have replaced a server executable: one ``change`` replaced as well
    makes it an update of its own, another one a part of the same.
    """
    parts: set[Path] = set()
    start = change.before
    for entry in earlier:
        servers = _replaced_servers(layout, entry)
        if servers and (entry.subject != GAME_FILES_SNAPSHOT or servers & _replaced_servers(layout, change)):
            break
        parts.update(servers or _updated_files(layout, entry))
        start = entry.before
    return {path for path in parts if _blob(start, path) != _blob(change.before, path)}


def _files_to_restore(change: _Change, current: Tree) -> _Undo:
    """Put the files ``change`` touched back to what they were before it."""
    files: dict[Path, TreeEntry | None] = {}
    changed_since: list[Path] = []
    for path in sorted(change.before.keys() | change.after.keys()):
        earlier = change.before.get(path)
        if earlier in (change.after.get(path), current.get(path)):
            continue
        if _blob(current, path) == _blob(change.after, path):
            files[path] = earlier
        else:
            changed_since.append(path)
    if files and not changed_since:
        return _Undo(change=change, files=files)
    detail = (
        "these files have changed since then: " + ", ".join(path.as_posix() for path in changed_since)
        if changed_since
        else "the game folder no longer matches that state"
    )
    return _Undo(
        problem=f"Going back to the previous SPT version did not work: {detail}",
        in_the_way=changed_since,
    )


def _pending_change(repo: Repo, layout: GameLayout) -> _Change | None:
    """Return the change of the SPT files the next operation would record.

    The files of an interrupted change are none: the next operation puts them
    back first.
    """
    if interrupted(repo.path):
        return None
    status = repo.status()
    untracked = [path for path in status.untracked if not is_kept_aside(path)]
    changed = [path for path in (*status.modified, *untracked) if is_game_program_path(path, layout)]
    if not changed:
        return None
    before = repo.tree("HEAD")
    unchanged = {path: entry for path, entry in before.items() if path not in changed}
    return _Change(
        subject=GAME_FILES_SNAPSHOT,
        commit="",
        previous="HEAD",
        date=datetime.now(UTC),
        before=before,
        after=unchanged | repo.store_files(changed, store=False),
    )


def _recorded_changes(repo: Repo) -> Iterator[_Change]:
    """Yield the recorded changes of the SPT files still in place, youngest first.

    A change a younger commit already took back is passed over, so undoing
    twice reaches the change before instead of the same one again. The oldest
    commit has no state before it to go back to.
    """
    taken_back: set[str] = set()
    taken_back_subjects: Counter[str] = Counter()
    for commit in repo.log()[:-1]:
        subject = _taken_back_subject(commit.subject)
        if subject is not None:
            if UNDO_TRAILER in commit.trailers:
                taken_back.add(commit.trailers[UNDO_TRAILER])
            else:
                taken_back_subjects[subject] += 1
        elif not _is_version_change(commit.subject) or commit.hash in taken_back:
            continue
        elif taken_back_subjects[commit.subject]:
            taken_back_subjects[commit.subject] -= 1
        else:
            yield _Change(
                subject=commit.subject,
                commit=commit.hash,
                previous=f"{commit.hash}^",
                date=commit.date,
                before=repo.tree(f"{commit.hash}^"),
                after=repo.tree(commit.hash),
            )


def _updated_files(layout: GameLayout, change: _Change) -> list[Path]:
    """Return the SPT files an update outside sptmod changed without the server.

    Configuration files do not count: players edit those by hand.
    """
    if change.subject != GAME_FILES_SNAPSHOT:
        return []
    return [
        path
        for path in change.before.keys() | change.after.keys()
        if _blob(change.before, path) != _blob(change.after, path)
        and is_game_program_path(path, layout)
        and not path.is_relative_to(layout.spt_data_dir / "configs")
        and not (path.parent == layout.runtime_dir and path.suffix.lower() == ".json")
        and path != LOADER_CONFIG_FILE
    ]


def _replaced_servers(layout: GameLayout, change: _Change) -> set[Path]:
    """Return the server executables ``change`` gave other content.

    Making a server executable changes its mode only, which is no new version.
    """
    return {
        program for program in layout.server_programs if _blob(change.before, program) != _blob(change.after, program)
    }


def _blob(state: Tree, path: Path) -> str:
    return state[path].blob if path in state else ""


def _named(files: list[Path]) -> str:
    shown = ", ".join(path.as_posix() for path in files[:_MAX_NAMED_FILES])
    return f"{shown} and {len(files) - _MAX_NAMED_FILES} more" if len(files) > _MAX_NAMED_FILES else shown


def _recorded_version(repo: Repo, layout: GameLayout, commit: str) -> str:
    """Return the SPT version the files recorded in ``commit`` report, if any."""
    recorded = repo.tree(commit)
    with tempfile.TemporaryDirectory(prefix="sptmod-", dir=staging_dir()) as temp_name:
        earlier = replace(layout, root=Path(temp_name))
        for file in (earlier.core_config_file, earlier.server_exe):
            if file in recorded:
                (earlier.root / file).parent.mkdir(parents=True, exist_ok=True)
                (earlier.root / file).write_bytes(repo.show_file_bytes(commit, file))
        return _named_version(earlier)


def _named_version(layout: GameLayout) -> str:
    """Return the SPT version the files of ``layout`` name, empty when they name none."""
    return read_core_json_version(layout) or read_pe_file_version(layout.root / layout.server_exe) or ""


def _taken_back_subject(subject: str) -> str | None:
    """Return the subject ``subject`` takes back, or ``None`` if it takes none."""
    if subject.startswith(UNDO_SUBJECT_PREFIX) and subject.endswith('"'):
        return subject[len(UNDO_SUBJECT_PREFIX) : -1]
    return None


def _is_version_change(subject: str) -> bool:
    """Return whether ``subject`` belongs to a change of the SPT program set."""
    return subject.startswith(SPT_COMMIT_PREFIX) or subject == GAME_FILES_SNAPSHOT
