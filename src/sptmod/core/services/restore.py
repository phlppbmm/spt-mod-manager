"""Going back to the state the game directory had when sptmod was set up on it.

Everything that is there now is recorded first, so nothing is lost for good,
and the way back is one switch like every other operation.
"""

import os.path
from collections.abc import Collection
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Final

from sptmod.core.change import Step, apply_change
from sptmod.core.errors import NOT_SET_UP, ConflictError, GitError, LaunchError, ModFileWriteError
from sptmod.core.game_dir import (
    BEPINEX_CONFIG_DIR,
    DOTNET_DIR,
    IL2CPP_PROXY_FILE,
    UNITY_LIBS_DIR,
    GameLayout,
    detect_layout,
    ensure_game_not_running,
    is_game_program_path,
    lacks_il2cpp_files,
    resolve_spt_version,
    store_spt_version,
)
from sptmod.core.launch.client_files import CLIENT_FILES_NOTE_NAME, restore_client_files
from sptmod.core.launch.launcher import RETURNING, launch_lock
from sptmod.core.models import (
    ACTIVE_STATES,
    MOD_TYPES,
    TRAILER_MOD,
    TRAILER_MOD_FORGE_ID,
    TRAILER_MOD_FORGE_VERSION_ID,
    TRAILER_MOD_LINK,
    TRAILER_MOD_SOURCE,
    TRAILER_MOD_STATE,
    TRAILER_MOD_TYPE,
    TRAILER_MOD_VERSION,
    CommitInfo,
    ModInfo,
    ModState,
)
from sptmod.core.modmeta import build_trailers, mod_info_from_commit
from sptmod.core.ownership import SNAPSHOT_PREFIX, Ledger, handover_trailers, read_ledger
from sptmod.core.records import Tree, TreeChanges, TreeEntry, ensure_reachable, is_readable, shown_name
from sptmod.core.repo import Repo
from sptmod.core.services.common import current_mods, mod_entry_of, mod_prefixes
from sptmod.core.services.introduction import Introduction, closed_below, is_within, read_introduction
from sptmod.core.services.profiles import back_up_profiles, drop_backups
from sptmod.core.services.removal import mod_folders
from sptmod.core.workspace import game_lock

NO_SETUP_STATE: Final = (
    "This folder was set up by an older version of sptmod, which did not record "
    "the state at setup, so there is nothing to go back to."
)
NOTHING_CHANGED: Final = "Nothing has changed since the setup, so there is nothing to take back."
NOTHING_ELSE_CHANGED: Final = "Nothing else has changed since the setup."
ORIGINALS_ARE_BACK: Final = (
    "The original game files are back in place, so the next start of the game takes several minutes."
)

_OPERATION: Final = RETURNING
_WHITELIST_FILE: Final = Path(".gitignore")
_PROGRAM_SUFFIXES: Final = (".exe", ".dll")


@dataclass(frozen=True)
class RestoreSetupPlan:
    """What :func:`restore_setup` would change right now.

    ``date`` is when the folder was set up. ``mods_removed`` names the mods
    that go, ones copied in by hand by their path, and ``mods_restored`` the
    ones that come back, whole or because their files were changed since.
    ``profiles`` are the player profiles that change or come back and
    ``profiles_removed`` the ones that were not there at setup and go. When
    going back is not possible ``available`` is false and ``reason`` says why.
    """

    available: bool
    reason: str = ""
    date: datetime | None = None
    mods_removed: list[str] = field(default_factory=list[str])
    mods_restored: list[str] = field(default_factory=list[str])
    profiles: list[Path] = field(default_factory=list[Path])
    profiles_removed: list[Path] = field(default_factory=list[Path])


@dataclass(frozen=True)
class RestoreSetupResult:
    """Outcome of :func:`restore_setup`.

    ``notice`` says what the player should know, such as that nothing had
    changed. ``version`` is the SPT version in place afterwards and
    ``backups`` the copies of the profiles that changed.
    """

    notice: str = ""
    version: str = ""
    backups: list[Path] = field(default_factory=list[Path])


@dataclass(frozen=True)
class _Adoption:
    """A mod that was there at setup and adopted then or later."""

    mod: ModInfo
    subject: str
    files: Tree


@dataclass
class _Way:
    """The way back: its steps, and what they mean for the player.

    Attributes:
        steps: The commits to make, the one securing the present state first.
        unrecorded: Files of mods nobody adopted that have to be written.
        discard: Files that were never recorded and go.
        emptied: Folders of mods that go.
        left_in_place: What stays because it cannot be recorded, as text.
        unknown_mods: Mods that could not be read before they were adopted.
    """

    steps: list[Step] = field(default_factory=list[Step])
    unrecorded: Tree = field(default_factory=dict[Path, TreeEntry])
    discard: list[Path] = field(default_factory=list[Path])
    emptied: list[Path] = field(default_factory=list[Path])
    left_in_place: list[str] = field(default_factory=list[str])
    unknown_mods: list[str] = field(default_factory=list[str])
    mods_removed: list[str] = field(default_factory=list[str])
    mods_restored: list[str] = field(default_factory=list[str])
    profiles: list[Path] = field(default_factory=list[Path])
    profiles_removed: list[Path] = field(default_factory=list[Path])


@dataclass(frozen=True)
class _Present:
    """The game directory as it is now.

    ``changed`` is what differs from ``recorded``, and ``files`` is both
    together: every managed file on the disk.
    """

    recorded: Tree
    changed: TreeChanges
    files: Tree
    untracked: list[Path]
    left_in_place: list[str]
    mods: list[ModInfo]
    ledger: Ledger


def plan_restore_setup(path: Path) -> RestoreSetupPlan:
    """Report what :func:`restore_setup` would change at ``path``.

    Reads only. A folder an older version set up has no recorded state to go
    back to, which the plan says instead of failing.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory.
        GitError: git failed.
    """
    layout = detect_layout(path)
    repo = Repo(path)
    introduction = read_introduction(repo)
    if introduction is None:
        return RestoreSetupPlan(available=False, reason=_unavailable(repo))
    try:
        way = _work_out(repo, layout, introduction, store=False)
    except (ConflictError, ModFileWriteError) as error:
        return RestoreSetupPlan(available=False, reason=str(error), date=introduction.date)
    return RestoreSetupPlan(
        available=True,
        date=introduction.date,
        mods_removed=way.mods_removed,
        mods_restored=way.mods_restored,
        profiles=way.profiles,
        profiles_removed=way.profiles_removed,
    )


def restore_setup(path: Path) -> RestoreSetupResult:
    """Put the game directory at ``path`` back to the state it had at setup.

    Every managed file becomes what it was: mods, settings, profiles and SPT
    itself. Mods installed since go, adopted ones return as adopted, and mods
    nobody ever adopted return as just that. What is there now is recorded
    first, mods copied in by hand included, and the profiles that change are
    copied into the game's own backups folder. Files that cannot be read or
    recorded and the history of a developer copy stay and are named in the
    notice.

    In a folder of SPT 5.0 the originals of the game files sptmod patched are
    put back as well. That comes last: a return that fails earlier leaves a game
    that starts, and one that is cut short is completed by the next.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory.
        GameRunningError: the SPT server or client is running.
        OperationInProgressError: another operation holds the game directory.
        LaunchError: SPT 5.0 is being launched or closed.
        ConflictError: SPT changed since a setup that did not record all of it.
        ModFileWriteError: a file could not be read, copied or written; nothing
            has changed.
        GitError: the state at setup was not recorded, or git failed.
    """
    layout = detect_layout(path)
    repo = Repo(path)
    keeps_launches_out = launch_lock(path, RETURNING) if layout.is_il2cpp else nullcontext()
    with keeps_launches_out, game_lock(path, _OPERATION):
        ensure_game_not_running()
        introduction = read_introduction(repo)
        if introduction is None:
            raise GitError(_unavailable(repo))
        way = _work_out(repo, layout, introduction, store=True)
        if not way.steps:
            game_files = _put_originals_back(layout)
            return RestoreSetupResult(
                notice=" ".join(
                    [NOTHING_ELSE_CHANGED if game_files else NOTHING_CHANGED, *_exceptions(way), *game_files]
                ),
                version=resolve_spt_version(layout, repo) or "",
            )
        backups = back_up_profiles(
            path, [file for file in (*way.profiles, *way.profiles_removed) if (path / file).is_file()]
        )
        try:
            apply_change(
                repo,
                _OPERATION,
                way.steps,
                discard=way.discard,
                unrecorded=way.unrecorded,
                emptied=way.emptied,
                subject="files of the game folder",
            )
        except BaseException:
            drop_backups(path, backups)
            raise
        # Where SPT does not say its version, the one given at setup holds again.
        store_spt_version(repo, introduction.spt_version)
        version = resolve_spt_version(layout, repo) or ""
        game_files = _put_originals_back(layout)
    return RestoreSetupResult(notice=" ".join([*_exceptions(way), *game_files]), version=version, backups=backups)


def _put_originals_back(layout: GameLayout) -> list[str]:
    """Undo the patching of the game files and say what came of it, nothing when none are patched.

    Everything else is back by now, so what fails here is told instead of raised.
    """
    if not layout.is_il2cpp or not (layout.root / CLIENT_FILES_NOTE_NAME).exists():
        return []
    try:
        patched = restore_client_files(layout)
    except LaunchError as error:
        return [str(error)]
    if not patched:
        return [ORIGINALS_ARE_BACK]
    return [
        f"These game files stay patched, because no original of them is kept: "
        f"{', '.join(file.as_posix() for file in patched)}. Copy them again from your own "
        f"Escape from Tarkov installation to have the originals back."
    ]


def _unavailable(repo: Repo) -> str:
    return NO_SETUP_STATE if repo.is_ours() and repo.head() else NOT_SET_UP


def _exceptions(way: _Way) -> list[str]:
    """Say what is not, or not known to be, as it was at setup."""
    notices: list[str] = []
    if way.left_in_place:
        notices.append(
            f"These stay as they are, because sptmod cannot record them: {', '.join(way.left_in_place)}."
        )
    if way.unknown_mods:
        notices.append(
            f"These mods could not be read at setup, so their state then is unknown. "
            f"They are as they were when you adopted them: {', '.join(way.unknown_mods)}."
        )
    return notices


def _read_present(repo: Repo, layout: GameLayout, introduction: Introduction, *, store: bool) -> _Present:
    """Read the game directory, with what differs from the last recorded state.

    Raises:
        ModFileWriteError: a recorded file cannot be read any more.
    """
    recorded = repo.tree("HEAD")
    folders = (*mod_prefixes(layout), BEPINEX_CONFIG_DIR)
    closed = [file for file in closed_below(repo.path, folders) if not is_within(file, introduction.unreadable)]
    # What is in a closed folder looks unchanged, whatever happened to it.
    ensure_reachable(repo.path, [file for file in (*recorded, *introduction.files) if is_within(file, closed)])
    status = repo.status()
    unknown = [file for file in introduction.unreadable if os.path.lexists(repo.path / file)]
    untracked = [file for file in status.untracked if not is_within(file, introduction.unreadable)]
    unreadable = {file for file in untracked if not is_readable(repo.path / file)}
    untracked = [file for file in untracked if file not in unreadable]
    paths = [*(file for file in status.modified if not is_within(file, introduction.unreadable)), *untracked]
    on_disk = repo.store_files(paths, store=store)
    changed = {file: on_disk.get(file) for file in paths}
    return _Present(
        recorded=recorded,
        changed=changed,
        files=_changed(recorded, changed),
        untracked=untracked,
        left_in_place=sorted(
            {shown_name(_unrecordable_part(file)) for file in (*status.unrecordable, *unreadable, *unknown, *closed)}
        ),
        mods=[mod for mod in current_mods(repo) if mod.state != ModState.REMOVED],
        ledger=read_ledger(repo, layout),
    )


def _with_later_adoptions(repo: Repo, introduction: Introduction) -> tuple[Introduction, list[str]]:
    """Complete ``introduction`` by what could be read only later.

    A mod that was unreadable at setup counts as it was when it was adopted.
    The names of those mods are returned as well.
    """
    files: Tree = {}
    names: dict[Path, str] = {}
    adoptions = repo.log({TRAILER_MOD_STATE: ModState.INSTALLED}) if introduction.unreadable else []
    for commit in adoptions:
        source = commit.trailers.get(TRAILER_MOD_SOURCE)
        unknown = [file for file in introduction.unreadable if source and file.is_relative_to(source)]
        if source and unknown and Path(source) not in names:
            names[Path(source)] = commit.trailers[TRAILER_MOD]
            files.update({file: entry for file, entry in repo.tree(commit.hash).items() if is_within(file, unknown)})
    unreadable = [file for file in introduction.unreadable if not is_within(file, names)]
    return replace(introduction, files=introduction.files | files, unreadable=unreadable), sorted(names.values())


def _unrecordable_part(file: Path) -> Path:
    """Return the developer copy ``file`` is the history of, or ``file`` itself."""
    for position, part in enumerate(file.parts):
        if part.casefold() == ".git":
            return Path(*file.parts[:position])
    return file


def _work_out(repo: Repo, layout: GameLayout, introduction: Introduction, *, store: bool) -> _Way:
    """Return the way back to ``introduction``, without steps when nothing changed.

    Raises:
        ConflictError: SPT changed since a setup that did not record all of it.
        ModFileWriteError: a recorded file cannot be read any more.
    """
    introduction, unknown_mods = _with_later_adoptions(repo, introduction)
    now = _read_present(repo, layout, introduction, store=store)
    # The whitelist of sptmod itself and what was unreadable at setup stay as they are.
    unknown = [_WHITELIST_FILE, *introduction.unreadable]
    if not introduction.knows_spt5 and lacks_il2cpp_files(introduction.files):
        # They were there, and without them the game does not start.
        _refuse_changed_spt(now, layout, introduction)
        unknown += [IL2CPP_PROXY_FILE, DOTNET_DIR, UNITY_LIBS_DIR]
    if not introduction.knows_spt5:
        unknown += _patchers_of_the_player(now, layout)
    wanted = {file: entry for file, entry in now.files.items() if is_within(file, unknown)} | introduction.files
    entries = _by_entry(layout, wanted)
    adoptions = _adoptions(repo, layout, entries)
    adopted = {file for adoption in adoptions for file in adoption.files}
    unmanaged = {
        entry: left
        for entry, files in entries.items()
        if (left := {file: content for file, content in files.items() if file not in adopted})
    }

    way = _Way(left_in_place=now.left_in_place, unknown_mods=unknown_mods)
    given_back = _mod_steps(way, now, adoptions)
    _name_unmanaged(way, now, layout, {*entries, *(mod_entry_of(file, layout) for file in unknown)}, unmanaged)
    if not given_back and now.files == wanted:
        return _Way(left_in_place=now.left_in_place, unknown_mods=unknown_mods)
    last = _changed(now.recorded, *(step.changes for step in way.steps))
    unrecorded = {file: entry for files in unmanaged.values() for file, entry in files.items()}
    target = {file: entry for file, entry in wanted.items() if file not in unrecorded}
    way.steps.append(
        Step(
            message="setup: back to the state at setup",
            changes={
                **{file: None for file in last if file not in target},
                **{file: entry for file, entry in target.items() if last.get(file) != entry},
            },
        )
    )
    way.unrecorded = {
        file: entry for file, entry in unrecorded.items() if now.files.get(file) != entry or file in now.recorded
    }
    way.discard = [file for file in now.untracked if file not in wanted]
    profiles = [
        file
        for file in sorted(now.files.keys() | wanted.keys())
        if file.parent == layout.profiles_dir and now.files.get(file) != wanted.get(file)
    ]
    way.profiles = [file for file in profiles if file in wanted]
    way.profiles_removed = [file for file in profiles if file not in wanted]
    return way


def _refuse_changed_spt(now: _Present, layout: GameLayout, introduction: Introduction) -> None:
    """Refuse to go back to an SPT that was not recorded whole when another one is in place now.

    Its programs tell: settings are edited and files get lost without a change
    of SPT, and a file a mod was put over goes with the mod.
    """
    if any(
        file in now.files
        and now.files[file].blob != entry.blob
        and file.suffix.lower() in _PROGRAM_SUFFIXES
        and is_game_program_path(file, layout)
        and not now.ledger.owner(file)
        for file, entry in introduction.files.items()
    ):
        raise ConflictError(
            f"SPT has changed since the setup, and the older version of sptmod that set this folder up "
            f"did not record all of its files, so two versions of SPT would be mixed. Install "
            f"{f'SPT {introduction.spt_version}' if introduction.spt_version else 'the SPT version of the setup'} "
            f"again first, then go back to the state at setup."
        )


def _patchers_of_the_player(now: _Present, layout: GameLayout) -> list[Path]:
    """Return the prepatchers there are now that came with no archive.

    A setup that did not look for them says nothing about them, so they may
    have been there already.
    """
    folders = layout.server_mod_dirs[1:]
    by_hand = {"", *(mod.name for mod in now.mods if any(map(Path(mod.source).is_relative_to, folders)))}
    return [
        entry
        for entry, files in _by_entry(layout, now.files).items()
        if entry.parent in folders and any(now.ledger.owner(file) in by_hand for file in files)
    ]


def _by_entry(layout: GameLayout, files: Tree) -> dict[Path, Tree]:
    """Return the files of every mod folder and loose mod file among ``files``."""
    entries: dict[Path, Tree] = {}
    for file, content in files.items():
        entry = mod_entry_of(file, layout)
        if entry is not None:
            entries.setdefault(entry, {})[file] = content
    return entries


def _adoptions(repo: Repo, layout: GameLayout, entries: dict[Path, Tree]) -> list[_Adoption]:
    """Return the mods adopted from files that were there at setup.

    ``entries`` are those files. A mod adopted more than once counts as it was
    adopted last, and keeps what the player said since about its link to the
    Forge: going back changes files, not which mod it is.
    """
    found: list[_Adoption] = []
    answers: dict[str, CommitInfo] = {}
    for commit in repo.log():
        mod = mod_info_from_commit(commit) if commit.trailers.get(TRAILER_MOD_TYPE) in MOD_TYPES else None
        if mod is not None and TRAILER_MOD_LINK in commit.trailers:
            answers.setdefault(mod.name, commit)
        if mod is None or mod.state != ModState.INSTALLED:
            continue
        # An answer is about the mod that was in place then, not an earlier one of that name.
        mod = _with_answer(mod, answers.pop(mod.name, None))
        files = entries.get(mod_entry_of(Path(mod.source), layout) or Path(), {})
        if Path(mod.source) not in entries:
            files = {file: entry for file, entry in files.items() if file.is_relative_to(mod.source)}
        known = any(other.mod.name == mod.name or other.files.keys() & files.keys() for other in found)
        if files and not known:
            found.append(_Adoption(mod=mod, subject=commit.subject, files=files))
    return found


def _with_answer(mod: ModInfo, answer: CommitInfo | None) -> ModInfo:
    """Return the adopted ``mod`` with the link ``answer`` gives it or takes from it."""
    if answer is None:
        return mod
    trailers = answer.trailers
    is_same_version = trailers.get(TRAILER_MOD_VERSION) == mod.version
    return replace(
        mod,
        forge_id=trailers.get(TRAILER_MOD_FORGE_ID, ""),
        forge_version_id=trailers.get(TRAILER_MOD_FORGE_VERSION_ID, "") if is_same_version else "",
    )


def _mod_steps(way: _Way, now: _Present, adoptions: list[_Adoption]) -> bool:
    """Add the steps securing the present state and giving every mod its files back.

    Every mod that goes or is put back is taken out first, which also ends its
    claim on files another mod was put over. Returns whether a mod has to
    change.
    """
    if now.changed:
        way.steps.append(Step(message=f"{SNAPSHOT_PREFIX}everything before {_OPERATION}", changes=now.changed))
    claimed: dict[str, set[Path]] = {}
    for file, layers in now.ledger.layers.items():
        for layer in layers:
            claimed.setdefault(layer.owner, set()).add(file)
    present = {mod.name: mod for mod in now.mods}
    put_back: list[_Adoption] = []
    for adoption in adoptions:
        name = adoption.mod.name
        mod = present.get(name)
        is_same = mod is not None and mod.state in ACTIVE_STATES and _described(mod) == _described(adoption.mod)
        is_intact = all(now.files.get(file) == entry for file, entry in adoption.files.items())
        if not is_same or not is_intact:
            way.mods_restored.append(name)
        is_alone = claimed.get(name) == adoption.files.keys() and all(
            len(now.ledger.layers[file]) == 1 for file in adoption.files
        )
        if not (is_same and is_intact and is_alone):
            put_back.append(adoption)
    going = [mod.name for mod in now.mods if mod.name not in {adoption.mod.name for adoption in adoptions}]
    way.mods_removed.extend(going)
    changes: dict[Path, TreeEntry | None] = dict(now.changed)
    for name in (*going, *(adoption.mod.name for adoption in put_back if adoption.mod.name in claimed)):
        step = Step(
            message=f"mod: {name} {ModState.REMOVED}",
            trailers={TRAILER_MOD: name, TRAILER_MOD_STATE: ModState.REMOVED},
            changes=dict.fromkeys(now.ledger.owned(name)),
        )
        way.steps.append(step)
        changes.update(step.changes)
    for adoption in put_back:
        trailers = handover_trailers(now.ledger, adoption.mod.name, adoption.files, leaving=changes)
        way.steps.append(
            Step(
                message=adoption.subject,
                trailers={**build_trailers(adoption.mod), **trailers},
                changes=adoption.files,
            )
        )
        changes.update(adoption.files)
    return bool(going or put_back)


def _name_unmanaged(
    way: _Way, now: _Present, layout: GameLayout, at_setup: Collection[Path | None], unmanaged: dict[Path, Tree]
) -> None:
    """Add the mods sptmod does not manage to the ones that go and come back."""
    managed = mod_folders(now.ledger, layout, {mod.name for mod in now.mods})
    here = _by_entry(layout, now.files)
    by_hand = [
        entry
        for entry, files in here.items()
        if entry not in at_setup and entry not in managed and any(not now.ledger.owner(file) for file in files)
    ]
    way.mods_removed.extend(entry.as_posix() for entry in sorted(by_hand))
    way.mods_restored.extend(
        entry.as_posix()
        for entry, files in sorted(unmanaged.items())
        if any(now.files.get(file) != content for file, content in files.items())
    )
    way.emptied = sorted(entry for entry in {*here, *managed} if entry not in at_setup)


def _described(mod: ModInfo) -> tuple[str, str, str]:
    return mod.version, mod.source, mod.forge_id


def _changed(files: Tree, *changes: TreeChanges) -> Tree:
    """Return ``files`` after ``changes``."""
    result: dict[Path, TreeEntry | None] = dict(files)
    for change in changes:
        result.update(change)
    return {file: entry for file, entry in result.items() if entry is not None}
