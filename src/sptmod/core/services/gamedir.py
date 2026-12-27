"""The game directory itself: browsing, locating, setup and launching.

Everything that happens before or around mod management: finding an SPT
installation on disk, turning one into a managed directory, recording its SPT
version and starting or stopping the game.
"""

import os.path
import shutil
import stat
import time
from collections.abc import Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Final

from sptmod.core.change import Step, interrupted, store_steps
from sptmod.core.errors import (
    AlreadyInitializedError,
    ConflictError,
    GitError,
    InvalidPathError,
    LaunchError,
    ModFileWriteError,
    ModNotFoundError,
    NotAGameDirError,
    SptVersionUnknownError,
)
from sptmod.core.game_dir import (
    GameLayout,
    ensure_game_not_running,
    is_game_dir,
    read_core_json_version,
    read_pe_file_version,
    resolve_spt_version,
    store_spt_version,
    validate_game_dir,
)
from sptmod.core.launch import (
    LaunchResult,
    LaunchStatus,
    LaunchStep,
    StopResult,
)
from sptmod.core.launch import launch_profile as _launch_profile
from sptmod.core.launch import launch_status as _launch_status
from sptmod.core.launch import stop_game as _stop_game
from sptmod.core.models import (
    ModInfo,
    Progress,
)
from sptmod.core.records import Tree, is_recordable, shown_name
from sptmod.core.repo import Repo
from sptmod.core.services.adoption import adoption_problem, adoption_step, adoption_target, describe_adoption
from sptmod.core.services.common import (
    mod_entry_of,
)
from sptmod.core.services.fika import (
    get_fika_settings,
)
from sptmod.core.services.introduction import (
    SPT_VERSION_TRAILER,
    find_closed_folders,
    record_introduction,
)
from sptmod.core.services.modsets import (
    ModSetMode,
    ModSetStep,
    apply_mod_set,
    list_mod_sets,
)
from sptmod.core.services.profiles import (
    list_profiles,
)
from sptmod.core.workspace import (
    game_lock,
    refuse_other_history,
    refuse_unfinished,
)

# The public surface of this module: the service functions behind the CLI and
# the RPC adapter, their result types, and the constants consumers read.


UNKNOWN_SPT_VERSION: Final = "unknown"


_LOCATE_MOUNTS: Final[tuple[str, ...]] = ("/mnt", "/media", "/opt")


_LOCATE_SKIP_NAMES: Final[frozenset[str]] = frozenset(
    {"node_modules", "__pycache__", "proc", "sys", "dev"}
)


_LOCATE_MAX_DEPTH: Final = 5


_LOCATE_MAX_RESULTS: Final = 10


_LOCATE_TIME_BUDGET: Final = 5.0


# The percentages a launch reserves for applying the mod set, before the
# server phase starts at five.
_MODSET_PERCENT_SPAN: Final = 4


@dataclass(frozen=True)
class NotAdoptedMod:
    """A mod that was there at setup and cannot be managed, and why."""

    path: Path
    reason: str


@dataclass(frozen=True)
class InitResult:
    """Outcome of :func:`init_game_dir`.

    ``pre_existing_mods`` lists every mod found in the game directory that can
    be managed, ``adopted`` the ones the ``adopt`` selection turned into
    install commits and ``not_adopted`` the ones that cannot be managed.
    ``warnings`` carries the layout detection notes, for instance when both
    runtime directories exist.
    """

    game_dir: Path
    commit: str
    spt_version: str
    warnings: list[str] = field(default_factory=list[str])
    pre_existing_mods: list[Path] = field(default_factory=list[Path])
    adopted: list[ModInfo] = field(default_factory=list[ModInfo])
    not_adopted: list[NotAdoptedMod] = field(default_factory=list[NotAdoptedMod])


@dataclass(frozen=True)
class DirectoryEntry:
    """One subdirectory of a browsed directory."""

    name: str
    path: Path
    is_game_dir: bool


@dataclass(frozen=True)
class DirectoryListing:
    """The subdirectories of one directory, for a folder picker.

    ``parent`` is None at the filesystem root, where browsing cannot go up.
    """

    path: Path
    parent: Path | None
    entries: list[DirectoryEntry] = field(default_factory=list[DirectoryEntry])


@dataclass(frozen=True)
class LocatedDirectory:
    """A directory the fingerprint search matched."""

    path: Path
    is_game_dir: bool


def list_directories(path: str | Path | None = None) -> DirectoryListing:
    """List the subdirectories of ``path`` for a folder picker.

    Without ``path`` the home directory of the current user is listed. Hidden
    directories are skipped, files are not reported, and the entries are
    sorted by name.

    Raises:
        InvalidPathError: ``path`` does not exist, is no directory or cannot
            be read.
    """
    target = Path(path).expanduser() if path is not None else Path.home()
    try:
        resolved = target.resolve()
        if not resolved.exists():
            raise InvalidPathError(f"{resolved} does not exist")
        if not resolved.is_dir():
            raise InvalidPathError(f"{resolved} is not a directory")
        children = sorted(
            (child for child in resolved.iterdir() if _is_listable_dir(child)),
            key=lambda child: child.name.casefold(),
        )
    except OSError as error:
        raise InvalidPathError(f"{target} cannot be read: {error}") from error
    return DirectoryListing(
        path=resolved,
        parent=resolved.parent if resolved.parent != resolved else None,
        entries=[
            DirectoryEntry(
                name=child.name, path=child, is_game_dir=_looks_like_game_dir(child)
            )
            for child in children
        ],
    )


def locate_directory(
    name: str,
    fingerprint: Sequence[str],
    *,
    roots: Sequence[Path] | None = None,
) -> list[LocatedDirectory]:
    """Find directories named ``name`` that contain every ``fingerprint`` entry.

    The browser hands a folder picker's selection over as a folder name plus a
    few of its entry names; this maps that back to absolute paths. Searched are
    the home directory and the mount points ``/mnt``, ``/media`` and ``/opt``
    where they exist, down to :data:`_LOCATE_MAX_DEPTH` levels, skipping hidden
    and notoriously deep directories. The search stops after
    :data:`_LOCATE_MAX_RESULTS` matches or :data:`_LOCATE_TIME_BUDGET` seconds.

    ``roots`` replaces those default search roots with the given directories.

    Raises:
        InvalidPathError: ``name`` is empty or contains a path separator.
    """
    if not name or "/" in name or "\\" in name:
        raise InvalidPathError(f"{name!r} is not a plain directory name")
    deadline = time.monotonic() + _LOCATE_TIME_BUDGET
    found: list[LocatedDirectory] = []
    seen: set[Path] = set()
    search_roots = (
        _locate_roots() if roots is None else [root for root in roots if root.is_dir()]
    )
    for root in search_roots:
        for candidate in _walk_for_name(root, name, deadline):
            if candidate in seen:
                continue
            seen.add(candidate)
            if not _matches_fingerprint(candidate, fingerprint):
                continue
            found.append(
                LocatedDirectory(
                    path=candidate, is_game_dir=_looks_like_game_dir(candidate)
                )
            )
            if len(found) >= _LOCATE_MAX_RESULTS:
                return found
    return found


def _is_listable_dir(path: Path) -> bool:
    return not path.name.startswith(".") and os.path.isdir(path)


def _looks_like_game_dir(path: Path) -> bool:
    """Answer :func:`is_game_dir` for a directory that may be unreadable."""
    try:
        return is_game_dir(path)
    except OSError:
        return False


def _locate_roots() -> list[Path]:
    roots = [Path.home(), *(Path(mount) for mount in _LOCATE_MOUNTS)]
    return [root for root in roots if root.is_dir()]


def _walk_for_name(root: Path, name: str, deadline: float) -> Iterator[Path]:
    """Yield directories named ``name`` below ``root``, breadth-first."""
    level = [root]
    for _ in range(_LOCATE_MAX_DEPTH):
        if not level or time.monotonic() > deadline:
            return
        children: list[Path] = []
        for directory in level:
            try:
                entries = sorted(directory.iterdir(), key=lambda entry: entry.name)
            except OSError:
                continue
            for entry in entries:
                if not _is_searchable_dir(entry):
                    continue
                if entry.name == name:
                    yield entry
                else:
                    children.append(entry)
        level = children


def _is_searchable_dir(path: Path) -> bool:
    return (
        not path.name.startswith(".")
        and path.name not in _LOCATE_SKIP_NAMES
        and os.path.isdir(path)
        and not os.path.islink(path)
    )


def _matches_fingerprint(candidate: Path, fingerprint: Sequence[str]) -> bool:
    return all(os.path.exists(candidate / entry) for entry in fingerprint)


def init_game_dir(
    path: Path,
    adopt: Sequence[Path] | bool = False,
    spt_version: str | None = None,
) -> InitResult:
    """Put the SPT installation at ``path`` under the care of sptmod.

    No file that is there changes. The complete state of the managed paths is
    recorded first, mods that will not be adopted included, as the state
    :func:`~sptmod.core.services.restore.restore_setup` goes back to. Then the
    initial commit ``chore: clean SPT <version>`` carrying the ``Spt-Version``
    trailer records everything except the mods.

    ``spt_version`` is the version a user supplies; it wins over the detection
    chain and is stored in the repository for later runs. Without it the
    version comes from :func:`~sptmod.core.game_dir.resolve_spt_version`, and
    when that finds nothing the call fails before anything is written, so the
    caller can ask for a version and repeat the init.

    The mods found are returned as ``pre_existing_mods`` (one path per mod
    folder or loose file, relative to the game directory). ``adopt`` selects
    which of them become install commits as :func:`adopt_mod` makes them:
    ``False`` adopts nothing, ``True`` all of them, and a sequence of paths
    exactly those. A mod that cannot be managed is reported in ``not_adopted``
    instead, whatever ``adopt`` says, and ends nothing.

    A setup that fails leaves the folder as it was; one that was killed is
    completed by the next call.

    Raises:
        NotAGameDirError: ``path`` is missing, is no directory or lacks a
            runtime directory or ``BepInEx/``.
        GameRunningError: the SPT server or client is running.
        SptVersionUnknownError: no SPT version was given and none could be
            detected.
        ConflictError: the folder or a managed one in it holds a history
            somebody else keeps, or a managed folder is a link.
        ModFileWriteError: a profile, a setting or a file of SPT cannot be
            read, or the folder cannot be written to.
        AlreadyInitializedError: ``path`` is set up already.
        GitError: git failed.
    """
    refuse_unfinished(path)
    return set_up_game_dir(path, adopt, spt_version)


def set_up_game_dir(
    path: Path, adopt: Sequence[Path] | bool = False, spt_version: str | None = None
) -> InitResult:
    """Do the work of :func:`init_game_dir`, also in a new installation that is not finished yet."""
    layout = validate_game_dir(path)
    ensure_game_not_running()
    version = (spt_version or "").strip() or _detect_spt_version(layout)
    if not version:
        raise SptVersionUnknownError(
            f"the SPT version of {path} cannot be detected, pass it explicitly"
        )
    try:
        with game_lock(path, "setting up the game folder", is_setup=True):
            return _set_up(layout, adopt, version, is_given=bool(spt_version))
    except OSError as error:
        raise ModFileWriteError(
            f"The game folder could not be set up: {error.strerror or error}. "
            f"Your files are as they were. Make sure the folder can be written to "
            f"and try again."
        ) from error


def _set_up(layout: GameLayout, adopt: Sequence[Path] | bool, version: str, *, is_given: bool) -> InitResult:
    """Record the game directory and leave nothing behind when that fails."""
    root = layout.root
    repo = Repo(root)
    is_new = not os.path.lexists(root / ".git")
    if not is_new:
        _refuse_other_histories(repo)
        repo.clear_stale_locks()
    has_rules = os.path.lexists(root / ".gitignore")
    try:
        repo.configure(layout)
        if is_given:
            store_spt_version(repo, version)
        closed = find_closed_folders(layout)
        present = repo.everything_untracked_under(Path("."))
        files = record_introduction(repo, layout, version, present, closed)
        found = dict.fromkeys(mod_entry_of(file, layout) for file in (*present, *closed))
        entries = [entry for entry in found if entry is not None]
        problems = {root / entry: problem for entry in entries if (problem := adoption_problem(root, entry))}
        manageable = [entry for entry in entries if root / entry not in problems]
        wanted = (manageable if adopt else []) if isinstance(adopt, bool) else adopt
        mods, steps, not_adopted = _adopt_selected(
            layout, files, [target for target in wanted if root / target not in problems]
        )
        baseline = {file: entry for file, entry in files.items() if mod_entry_of(file, layout) is None}
        commits = store_steps(
            repo, "", [Step(f"chore: clean SPT {version}", {SPT_VERSION_TRAILER: version}, baseline), *steps]
        )
        adopted = [
            replace(mod, commit=commit, date=repo.commit_info(commit).date)
            for mod, commit in zip(mods, commits[1:], strict=True)
        ]
        # What a game started meanwhile wrote would be recorded in part only.
        ensure_game_not_running()
        repo.move_head(commits[-1])
    except BaseException:
        if is_new:
            _remove_records(root / ".git")
        if not has_rules:
            with suppress(OSError):
                (root / ".gitignore").unlink(missing_ok=True)
        raise
    repo.tidy()
    nameless = [file for file in present if not is_recordable(file) and mod_entry_of(file, layout) is None]
    return InitResult(
        game_dir=root,
        commit=commits[0],
        spt_version=version,
        warnings=[
            *([layout.warning] if layout.warning else []),
            *(
                f"{shown_name(file)} is not part of the recorded state, because sptmod cannot record its name"
                for file in nameless
            ),
        ],
        pre_existing_mods=manageable,
        adopted=adopted,
        not_adopted=[
            *(
                NotAdoptedMod(path=Path(shown_name(target.relative_to(root))), reason=problem)
                for target, problem in problems.items()
            ),
            *not_adopted,
        ],
    )


def _adopt_selected(
    layout: GameLayout, files: Tree, selected: Sequence[Path]
) -> tuple[list[ModInfo], list[Step], list[NotAdoptedMod]]:
    """Return the mods ``selected`` become, the steps adopting them and the ones that cannot be."""
    mods: list[ModInfo] = []
    steps: list[Step] = []
    not_adopted: list[NotAdoptedMod] = []
    left = dict(files)
    for target in dict.fromkeys(selected):
        try:
            relative = adoption_target(layout.root, layout, target)
            mod = describe_adoption(layout.root, layout, relative, mods)
            own = {file: entry for file, entry in left.items() if file.is_relative_to(relative)}
            if not own:
                raise ConflictError(f"cannot adopt {relative.as_posix()}: it holds no files of its own")
        except (ConflictError, ModNotFoundError, NotAGameDirError) as error:
            not_adopted.append(NotAdoptedMod(path=Path(shown_name(target)), reason=str(error)))
            continue
        left = {file: entry for file, entry in left.items() if file not in own}
        mods.append(mod)
        steps.append(adoption_step(mod, own))
    return mods, steps, not_adopted


def _refuse_other_histories(repo: Repo) -> None:
    """Make sure the repository in the game directory is an unfinished one of sptmod.

    Raises:
        AlreadyInitializedError: sptmod is set up already.
        ConflictError: the repository belongs to somebody else.
    """
    is_set_up = is_unfinished = False
    with suppress(GitError):
        if repo.is_ours():
            is_set_up = bool(repo.head())
            is_unfinished = not is_set_up
        else:
            is_unfinished = repo.is_unused()
    if is_set_up:
        raise AlreadyInitializedError(f"{repo.path} is already set up with sptmod")
    if not is_unfinished:
        raise ConflictError(
            f"{repo.path} already holds a history of its own in the folder .git, "
            f"which sptmod did not create and will not touch. sptmod needs that "
            f"place for itself: move the folder .git somewhere else, then set up "
            f"the game folder again."
        )


def _remove_records(folder: Path) -> None:
    """Delete the repository ``folder``, with the files git made read-only."""
    for entry in folder.rglob("*"):
        with suppress(OSError):
            entry.chmod(stat.S_IRWXU)
    shutil.rmtree(folder, ignore_errors=True)


def _detect_spt_version(layout: GameLayout) -> str | None:
    """Return the detected SPT version of ``layout`` before any git init.

    The stored answer of an earlier run is only part of the chain once the game
    directory is a repository.
    """
    if (layout.root / ".git" / "HEAD").exists():
        return resolve_spt_version(layout, Repo(layout.root))
    return read_core_json_version(layout) or read_pe_file_version(
        layout.root / layout.server_exe
    )


def set_spt_version(path: Path, version: str) -> str:
    """Store ``version`` as the SPT version of the game directory ``path``.

    The answer a user gives when neither the core config nor the server
    executable reveals a version. It is kept in the local git config of the
    game repository, so :func:`~sptmod.core.game_dir.resolve_spt_version`
    picks it up on every later run.

    Args:
        path: The game directory.
        version: The SPT version to store, for example ``4.1.2``.

    Returns:
        The stored version, stripped of surrounding whitespace.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory.
        ValueError: ``version`` is empty.
        GitError: ``path`` is no git repository or git failed.
    """
    validate_game_dir(path)
    cleaned = version.strip()
    if not cleaned:
        raise ValueError("the SPT version must not be empty")
    repo = Repo(path)
    refuse_unfinished(path)
    refuse_other_history(repo)
    store_spt_version(repo, cleaned)
    return cleaned


def launch_profile(
    path: Path,
    profile_id: str,
    stop_server_on_exit: bool = True,
    mod_set: ModSetMode = "apply",
    progress: Progress | None = None,
    *,
    store_path: Path | None = None,
    fika_path: Path | None = None,
) -> LaunchResult:
    """Start the SPT server and the game at ``path`` for one player profile.

    Applies the mod set the profile is bound to, then reuses a server that is
    already answering or starts one, waits until it is ready, signs the profile
    in and starts the game. The started programs outlive this call.

    A profile without a bound set is played with the mods as they are.
    ``mod_set`` decides what happens with a bound set: ``apply`` refuses to
    launch when the set names mods the installation does not have,
    ``ignore_missing`` applies the rest of the set anyway, and ``skip`` leaves
    the mods untouched. Nothing is started before the mods are the set's.

    A game directory that joins a Fika host starts no server of its own: the
    profile is played on that host, which has to be answering already.

    Args:
        path: The tracked game directory.
        profile_id: The profile to play, named by its file name without the
            extension.
        stop_server_on_exit: Close the server when the game closes.
        mod_set: How the mod set bound to the profile is handled.
        progress: Optional callback for the phases of the launch.
        store_path: Mod set file; defaults to :func:`default_modsets_path`.
        fika_path: Fika settings file; defaults to :func:`default_fika_path`.

    Returns:
        The profile, its player name and the started processes.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory.
        InvalidMetadataError: The stored mod sets are unreadable, so the set a
            profile is bound to cannot be determined; nothing was started.
            ``mod_set="skip"`` does not read the stored sets and starts anyway.
        ModSetIncompleteError: The bound set names mods the installation does
            not have; nothing was started.
        GameRunningError: The game is already running.
        ModFileWriteError: An earlier operation was interrupted and could not
            be undone; nothing was started.
        OperationInProgressError: Another operation did not finish in time.
        ServerPortBusyError: Another program holds the server's address.
        FikaHostUnreachableError: The Fika host does not answer as an SPT
            server.
        LoginFailedError: The server does not know the profile.
        LauncherSettingsError: The settings of the official SPT launcher are
            missing or unusable.
        LaunchError: A program is missing, could not be started, the server
            did not answer in time, no usable address is set for the Fika
            host, or the host knows no such profile.
    """
    refuse_unfinished(path)
    if interrupted(path):
        with game_lock(path, "undoing an interrupted change", progress):
            pass
    bound = None if mod_set == "skip" else _bound_set(path, profile_id, store_path)
    if bound is not None:
        _report_mod_set(path, profile_id, progress)
        apply_mod_set(
            path,
            bound,
            mod_set == "ignore_missing",
            _mod_set_progress(progress),
            store_path=store_path,
        )
    settings = get_fika_settings(path, fika_path=fika_path)
    host = settings.base_url if settings.role == "client" else ""
    if settings.role == "client" and not host:
        raise LaunchError(
            "No usable address is set for the Fika host. Set it in the settings."
        )
    return _launch_profile(
        path, profile_id, stop_server_on_exit, progress, fika_host=host
    )


def _bound_set(path: Path, profile_id: str, store_path: Path | None) -> str | None:
    """Return the name of the mod set ``profile_id`` is played with."""
    overview = list_mod_sets(path, store_path=store_path)
    for binding in overview.bindings:
        if binding.profile_id == profile_id:
            return binding.set_name
    return None


def _report_mod_set(path: Path, profile_id: str, progress: Progress | None) -> None:
    """Announce the mod set phase of a launch by the player name of the profile."""
    if progress is None:
        return
    nickname = next(
        (
            summary.nickname
            for summary in list_profiles(path)
            if summary.profile_id == profile_id and summary.nickname
        ),
        profile_id,
    )
    progress(
        step=LaunchStep.MODSET,
        percent=0,
        message=f"Applying the mod set for {nickname}",
    )


def _mod_set_progress(progress: Progress | None) -> Progress | None:
    """Report the steps of applying a mod set as the launch's own phase.

    The mod set is the first slice of the launch, so its own progress is
    scaled into the percentages before the server starts. Its closing step is
    left out: it carries the same name as the closing step of the launch and
    would look like a game that is ready to play.
    """
    if progress is None:
        return None

    def report(step: str, percent: int, message: str) -> None:
        if step != ModSetStep.DONE:
            progress(LaunchStep.MODSET, percent * _MODSET_PERCENT_SPAN // 100, message)

    return report


def launch_status(path: Path) -> LaunchStatus:
    """Report whether the SPT server and the game at ``path`` are running.

    Reads only, and never fails: an installation nothing is known about
    reports nothing running. A server or game started outside sptmod is
    reported as well, and marked as one sptmod cannot close.
    """
    return _launch_status(path)


def stop_game(path: Path) -> StopResult:
    """Close the game and the SPT server sptmod started at ``path``.

    Only what sptmod started here is closed, together with everything that game
    started; a server or game that was already running is left alone. Progress
    the game has not saved yet is lost, so callers ask before calling this. The
    result says in plain words what was closed.

    Raises:
        NotAGameDirError: a new installation in ``path`` is not finished.
    """
    refuse_unfinished(path)
    return _stop_game(path)
