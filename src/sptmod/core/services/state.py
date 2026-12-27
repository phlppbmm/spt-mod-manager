"""Read-only state queries, the installability guard and snapshots.

What the manager knows about a game directory without changing it: the mod
list, a mod's files, the commit history and the interpreted working-tree
status. The guard :func:`ensure_installable` and the lock-free
:func:`take_snapshot` live here too, because both build on :func:`status`.
"""

import os
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Final

from sptmod.core.change import has_lost_head, is_kept_aside
from sptmod.core.errors import (
    NOT_SET_UP,
    ConflictError,
    DirtyTreeError,
    GitError,
    OperationInProgressError,
)
from sptmod.core.game_dir import (
    BEPINEX_CONFIG_DIR,
    IL2CPP_PROXY_FILE,
    GameLayout,
    detect_layout,
    ensure_game_not_running,
    is_game_program_path,
    lacks_il2cpp_files,
    resolve_spt_version,
    store_spt_version,
)
from sptmod.core.models import (
    ACTIVE_STATES,
    TRAILER_MOD,
    CommitInfo,
    ModFile,
    ModInfo,
    RepoStatus,
)
from sptmod.core.ownership import SNAPSHOT_PREFIX, Ledger, present_ledger
from sptmod.core.repo import Repo, ensure_git_available
from sptmod.core.services.common import (
    GAME_FILES_SNAPSHOT,
    PROGRAM_FILES_SNAPSHOT,
    current_mods,
    mod_entry_of,
    mods_in,
    owning_mod_dir,
    resolve_mod,
    spt_parts_in,
)
from sptmod.core.services.introduction import files_left_alone
from sptmod.core.services.removal import mod_folders, remove_leftovers
from sptmod.core.workspace import game_lock, refuse_unfinished

_SNAPSHOT_TIME_FORMAT: Final = "%Y-%m-%d %H:%M:%S"
_MOD_SETTINGS_MESSAGE: Final = f"{SNAPSHOT_PREFIX}mod settings changed"


@dataclass(frozen=True)
class ManualMod:
    """Files below a mod path no mod accounts for, grouped by their mod folder.

    ``path`` is the mod folder, or the file itself for a loose plugin,
    relative to the game directory; ``files`` are the files in it, untracked
    ones and ones that were recorded because a mod was put over them.
    """

    path: Path
    files: list[Path] = field(default_factory=list[Path])


@dataclass(frozen=True)
class StatusReport:
    """The interpreted working-tree status of a game directory.

    ``modified_mod_settings`` holds the tracked files an active mod rewrote
    inside its own directory; ``game_files_changed`` holds the changed and
    deleted files of the SPT installation itself, which no mod is responsible
    for. ``other_modified`` and ``other_untracked`` hold everything that is
    neither a profile, a BepInEx config, a mod setting, a game file nor an
    untracked file below a mod path. ``spt_version`` is the locally resolved
    SPT version, empty when unknown.
    """

    spt_version: str = ""
    modified_profiles: list[Path] = field(default_factory=list[Path])
    modified_configs: list[Path] = field(default_factory=list[Path])
    modified_mod_settings: list[Path] = field(default_factory=list[Path])
    manual_mods: list[ManualMod] = field(default_factory=list[ManualMod])
    game_files_changed: list[Path] = field(default_factory=list[Path])
    other_modified: list[Path] = field(default_factory=list[Path])
    other_untracked: list[Path] = field(default_factory=list[Path])


@dataclass(frozen=True)
class SnapshotResult:
    """Outcome of :func:`snapshot`.

    ``commit`` and ``files`` describe the snapshot of the profiles and
    configs; both stay empty when only game files or mod settings had to be
    secured. ``game_files`` and ``mod_settings`` hold the files of the two
    commits taken before it.
    """

    commit: str
    message: str
    files: list[Path] = field(default_factory=list[Path])
    game_files: list[Path] = field(default_factory=list[Path])
    mod_settings: list[Path] = field(default_factory=list[Path])


def list_mods(path: Path, include_all: bool = False) -> list[ModInfo]:
    """Return the mods known to the repository at ``path``, newest first.

    The state of a mod is the state of the youngest commit carrying its
    ``Mod:`` trailer. By default only active mods are returned, meaning mods
    whose state is one of ``ACTIVE_STATES``; ``include_all`` also returns
    disabled and removed ones.

    Raises:
        ModFileWriteError: recorded data was damaged and has been repaired as
            far as possible; the next call works.
        GitError: git failed.
    """
    refuse_unfinished(path)
    mods = mods_in(_commits(Repo(path)))
    if include_all:
        return mods
    return [mod for mod in mods if mod.state in ACTIVE_STATES]


def mod_files(path: Path, name: str) -> list[ModFile]:
    """Return the files touched by the youngest commit of mod ``name``.

    For an active mod these are the files its install commit added; for a
    disabled or removed mod they are the files that were deleted with it.

    Raises:
        ModNotFoundError: no mod matches ``name``.
        AmbiguousModError: several mods match ``name``; the error lists them.
        GitError: git failed.
    """
    repo = Repo(path)
    mod = resolve_mod(current_mods(repo), name)
    return repo.show_files(mod.commit)


def history(path: Path, name: str | None = None) -> list[CommitInfo]:
    """Return the commits of the repository at ``path``, newest first.

    Without ``name`` the full history is returned, including snapshots and the
    initial commit. With ``name`` only the commits carrying that mod's
    ``Mod:`` trailer are returned; the match is case-insensitive.

    Raises:
        ModNotFoundError: no mod matches ``name``.
        AmbiguousModError: several mods match ``name``; the error lists them.
        GitError: git failed.
    """
    refuse_unfinished(path)
    repo = Repo(path)
    if name is None:
        return repo.log()
    mod = resolve_mod(current_mods(repo), name)
    return [commit for commit in repo.log() if commit.trailers.get(TRAILER_MOD) == mod.name]


def status(path: Path) -> StatusReport:
    """Interpret the working-tree status of the game directory at ``path``.

    Sorts the modified files into player profiles, which change normally
    while playing and belong into a :func:`snapshot`, BepInEx configs,
    settings an active mod rewrote inside its own directory, files of the SPT
    installation itself and everything else. A changed or deleted tracked
    file below an active mod's directory is that mod's own doing and is
    reported under ``modified_mod_settings``; one no mod commit accounts for
    at all belongs to SPT, not to a mod -- an SPT update rewrote it -- and is
    reported under ``game_files_changed``, and so is an untracked file of the
    SPT program set, which a repository initialized before the whitelist
    covered those files has never committed. Untracked files below the mod
    paths are grouped per mod folder as manual installs a caller can offer to
    :func:`adopt_mod`; all other untracked files are reported as they are. Untracked files below the
    profile and config paths join the modified ones there, because a
    :func:`snapshot` commits them together. Untracked files an active mod
    writes inside its own directory are runtime data and are left out of the
    report entirely, and so are files sptmod itself put aside as ``<name>.kept``.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory.
        ModFileWriteError: recorded data was damaged and has been repaired as
            far as possible; the next call works.
        GitError: git failed.
    """
    layout = detect_layout(path)
    repo = Repo(path)
    commits = read_history(repo)
    if repo.is_ours():
        repo.write_whitelist(layout)
    return _interpret(repo, layout, repo.status(), commits)


def read_history(repo: Repo) -> list[CommitInfo]:
    """Return the history of a folder that is set up, newest first.

    Raises:
        NotAGameDirError: a new installation in the folder is not finished.
        GitMissingError: git is not installed.
        GitError: the folder is not set up, or git failed.
    """
    refuse_unfinished(repo.path)
    if not (repo.path / ".git").exists():
        ensure_git_available()
        raise GitError(NOT_SET_UP)
    return _commits(repo)


def _commits(repo: Repo) -> list[CommitInfo]:
    """Return the history, after a repair when its newest commit cannot be read."""
    with suppress(GitError):
        if commits := repo.log():
            return commits
    if has_lost_head(repo):
        with game_lock(repo.path, "repairing what sptmod recorded"):
            pass
    return repo.log()


def _interpret(repo: Repo, layout: GameLayout, raw: RepoStatus, commits: list[CommitInfo]) -> StatusReport:
    """Sort ``raw`` into a report as :func:`status` describes it."""
    ledger = present_ledger(repo, layout, commits) if commits else Ledger("", {})
    # Mods write runtime data -- editor defaults, generated overrides -- into
    # their own directory while the game runs. Those files are neither a manual
    # install nor tampering.
    active = mod_folders(ledger, layout, {mod.name for mod in mods_in(commits) if mod.state in ACTIVE_STATES})
    modified_profiles: list[Path] = []
    modified_configs: list[Path] = []
    changed_rest: list[Path] = []
    modified_mod_settings: list[Path] = []
    game_files_changed: list[Path] = []
    other_modified: list[Path] = []
    other_untracked: list[Path] = []
    manual_files: dict[Path, list[Path]] = {}

    for entry in raw.modified:
        _group_snapshot_path(
            entry, layout, modified_profiles, modified_configs, changed_rest
        )
    for entry in changed_rest:
        if owning_mod_dir(entry, layout) in active:
            modified_mod_settings.append(entry)
        elif ledger.owner(entry):
            other_modified.append(entry)
        elif mod_entry_of(entry, layout) is not None:
            modified_mod_settings.append(entry)
        else:
            game_files_changed.append(entry)

    for entry in raw.untracked:
        if owning_mod_dir(entry, layout) in active or is_kept_aside(entry):
            continue
        top = mod_entry_of(entry, layout)
        if top is not None:
            manual_files.setdefault(top, []).append(entry)
            continue
        if is_game_program_path(entry, layout):
            game_files_changed.append(entry)
            continue
        _group_snapshot_path(
            entry, layout, modified_profiles, modified_configs, other_untracked
        )

    for top, entry in _recorded_without_mod(ledger, layout, active):
        manual_files.setdefault(top, []).append(entry)

    return StatusReport(
        spt_version=resolve_spt_version(layout, repo) or "",
        modified_profiles=modified_profiles,
        modified_configs=modified_configs,
        modified_mod_settings=modified_mod_settings,
        manual_mods=[
            ManualMod(path=top, files=files) for top, files in manual_files.items()
        ],
        game_files_changed=game_files_changed,
        other_modified=other_modified,
        other_untracked=other_untracked,
    )


def _recorded_without_mod(ledger: Ledger, layout: GameLayout, active: set[Path]) -> list[tuple[Path, Path]]:
    """Return mod folder and path of every recorded mod file no mod accounts for."""
    return [
        (top, file)
        for file, layers in ledger.layers.items()
        if not layers[-1].owner
        and file in ledger.tree
        and owning_mod_dir(file, layout) not in active
        and (top := mod_entry_of(file, layout)) is not None
    ]


def snapshot(path: Path, message: str | None = None) -> SnapshotResult:
    """Secure what the game directory at ``path`` changed on its own.

    Game files an SPT update rewrote and settings an active mod rewrote inside
    its own directory are secured first, exactly as before a mod operation;
    then the changed files below the profile directory and ``BepInEx/config/``
    are committed as ``snapshot: <message>``, defaulting to a timestamp,
    without any ``Mod:`` trailer. Changed mod files no active mod owns stay
    uncommitted.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory.
        GitError: nothing snapshotable changed, or git failed.
    """
    with game_lock(path, "securing your profile"):
        return take_snapshot(path, message)


def take_snapshot(path: Path, message: str | None) -> SnapshotResult:
    """Secure game files, mod settings and profile changes without the lock."""
    repo = Repo(path)
    text = message or datetime.now().strftime(_SNAPSHOT_TIME_FORMAT)
    report = status(path)
    secure_updated_files(repo, report)
    paths = [*report.modified_profiles, *report.modified_configs]
    if not (paths or report.game_files_changed or report.modified_mod_settings):
        raise GitError(f"{path} has no changes to snapshot")
    result = SnapshotResult(
        commit="",
        message=text,
        game_files=report.game_files_changed,
        mod_settings=report.modified_mod_settings,
    )
    if not paths:
        return result
    commit_hash = repo.commit(f"{SNAPSHOT_PREFIX}{text}", paths=paths)
    return replace(
        result,
        commit=commit_hash,
        files=[mod_file.path for mod_file in repo.show_files(commit_hash)],
    )


def secure_updated_files(repo: Repo, report: StatusReport) -> None:
    """Commit the game files an SPT update rewrote and the settings mods changed.

    Game files come first and the SPT version is read again and stored right
    after them, because an update usually raises it. Program files a repository
    from an older version never tracked are recorded on their own, because
    recording them is no update. They come after an update found at the same
    time: they may be files of the new version, and in the state before it they
    would pass for the old one.
    """
    if report.game_files_changed:
        first_recorded = _first_recorded(repo, report.game_files_changed)
        updated = [file for file in report.game_files_changed if file not in first_recorded]
        if updated:
            repo.commit(GAME_FILES_SNAPSHOT, paths=updated)
        if first_recorded:
            repo.commit(PROGRAM_FILES_SNAPSHOT, paths=first_recorded)
        _store_detected_version(repo)
    if report.modified_mod_settings:
        repo.commit(_MOD_SETTINGS_MESSAGE, paths=report.modified_mod_settings)


def _first_recorded(repo: Repo, changed: list[Path]) -> list[Path]:
    """Return the files of ``changed`` only a newer whitelist made visible.

    That is the case exactly when the server executable is there and was never
    recorded, or the same for the files new in SPT 5; the rewritten whitelist
    itself goes with them. Rewritten on its own, it is no update of SPT either.
    """
    if changed == [Path(".gitignore")]:
        return changed
    head = repo.head()
    recorded = repo.tree(head) if head else {}
    programs = (IL2CPP_PROXY_FILE,) if lacks_il2cpp_files(recorded) else detect_layout(repo.path).server_programs
    if any(program in recorded for program in programs) or not any(program in changed for program in programs):
        return []
    return [file for file in changed if file not in recorded or file == Path(".gitignore")]


def check_installable(repo: Repo) -> None:
    """Run :func:`ensure_installable` before a download or an extraction starts.

    Skipped while another operation holds the game directory: its unfinished
    files are nothing to judge, and the check runs again before anything is
    changed.
    """
    with (
        suppress(OperationInProgressError),
        game_lock(repo.path, "checking the game folder", timeout=0),
    ):
        ensure_installable(repo)


def ensure_installable(repo: Repo, commits: list[CommitInfo] | None = None) -> list[CommitInfo]:
    """Ensure the game is closed and the working tree is clean.

    Changed profiles and BepInEx configs are the normal aftermath of playing
    and are silently secured in an automatic snapshot commit, so the user
    never has to know about the underlying version control. Settings an active
    mod rewrote inside its own directory are secured the same way, and so are
    game files an SPT update rewrote or deleted; after the latter the SPT
    version is read again and stored, because an update usually raises it. The
    whitelist is refreshed first, so a repository from an older version records
    the program files it never tracked, in a commit of their own. Files of a
    disabled or removed mod an older version left behind are deleted.
    Only untracked files the manager cannot account for (mods copied in by hand
    since the setup) and changed mod files no active mod owns stop the
    operation, in plain language; a mod that was there at setup and was never
    adopted does not. The caller holds the lock of the game directory.

    ``commits`` is the history, when the caller has read it since it took the
    lock. Returns the history as it is afterwards, newest first.

    Raises:
        ConflictError: an older version switched off a part of SPT.
        DirtyTreeError: the game folder holds files sptmod does not manage.
        GameRunningError: the SPT server or client is running.
        GitError: git failed.
    """
    ensure_game_not_running()
    layout = detect_layout(repo.path)
    commits = read_history(repo) if commits is None else commits
    _refuse_switched_off_spt(repo, commits)
    repo.write_whitelist(layout)
    if remove_leftovers(repo, layout, commits):
        commits = repo.log()
    raw = repo.status()
    if not raw.modified and not raw.untracked:
        return commits
    report = _interpret(repo, layout, raw, commits)
    _reject_unmanaged(repo, layout, report)
    secure_updated_files(repo, report)
    if report.modified_profiles or report.modified_configs:
        take_snapshot(repo.path, "automatic snapshot before changing mods")
    return repo.log()


def _refuse_switched_off_spt(repo: Repo, commits: list[CommitInfo]) -> None:
    """Refuse a folder where a part of SPT adopted as a mod was taken out and is still gone.

    What was recorded there since tells that it came back in between.
    """
    for part in spt_parts_in(commits):
        if part.state in ACTIVE_STATES:
            continue
        last = [change for change in repo.changes_in("HEAD", [Path(part.source)]) if change.files][-1:]
        if any(
            change.commit.hash == part.commit and not any(os.path.lexists(repo.path / file) for file in change.files)
            for change in last
        ):
            raise ConflictError(
                "SPT's own plugins are switched off in this folder, so the game cannot work; go back to "
                "the state at setup or copy them from the SPT release to get them back."
            )


def _store_detected_version(repo: Repo) -> None:
    """Store the SPT version the game directory now reports, if it reports one."""
    version = resolve_spt_version(detect_layout(repo.path), repo)
    if version is not None:
        store_spt_version(repo, version)


def _reject_unmanaged(repo: Repo, layout: GameLayout, report: StatusReport) -> None:
    blockers: list[str] = []
    if report.manual_mods:
        known = {mod_entry_of(file, layout) for file in files_left_alone(repo, layout, repo.log())}
        recorded = repo.tree(repo.head())
        blockers = [
            str(mod.path)
            for mod in report.manual_mods
            if mod.path not in known and any(file not in recorded for file in mod.files)
        ]
    blockers += [str(p) for p in report.other_modified + report.other_untracked]
    if not blockers:
        return
    listed = ", ".join(blockers[:5]) + (" …" if len(blockers) > 5 else "")
    raise DirtyTreeError(
        "there are files in the game folder sptmod does not manage: "
        f"{listed}. If these are mods you installed manually, add them "
        "via adopt; otherwise move them out of the game folder."
    )


def _group_snapshot_path(
    entry: Path,
    layout: GameLayout,
    profiles: list[Path],
    configs: list[Path],
    rest: list[Path],
) -> None:
    if entry.is_relative_to(layout.profiles_dir):
        profiles.append(entry)
    elif entry.is_relative_to(BEPINEX_CONFIG_DIR):
        configs.append(entry)
    else:
        rest.append(entry)
