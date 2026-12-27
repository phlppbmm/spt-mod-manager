"""Running one launch: the server, the sign-in and the game client."""

import json
import time
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Final

from sptmod.core import game_dir, sptserver
from sptmod.core.errors import (
    FikaHostUnreachableError,
    GameRunningError,
    LaunchError,
    LoginFailedError,
    OperationInProgressError,
    ServerPortBusyError,
)
from sptmod.core.game_dir import GameLayout, GameProcess, detect_layout
from sptmod.core.launch.bundles import fetch_bundles
from sptmod.core.launch.client_files import prepare_client_files
from sptmod.core.launch.first_start import files_missing
from sptmod.core.launch.process import live_ref, running_ref, terminate
from sptmod.core.launch.spawn import check_spt5_ready, spawn_client, spawn_server, spawn_watcher
from sptmod.core.launch.state import (
    CLIENT_MODE,
    LaunchState,
    ProcessRef,
    clear_state,
    log,
    read_state,
    write_state,
)
from sptmod.core.models import Json, Progress
from sptmod.core.workspace import LOCK_FILE_NAME, acquire_lock, release_lock

LAUNCH_LOCK_FILE_NAME: Final = ".sptmod-launch.lock"
# What the holder of the launch lock is doing, as recorded in the lock file.
LAUNCHING: Final = "starting the game"
CLOSING: Final = "closing the game and its server"
RETURNING: Final = "going back to the state at setup"
_REFUSALS: Final[dict[str, str]] = {
    LAUNCHING: "A launch is already in progress. Wait for it to finish.",
    CLOSING: "The game or its server is still being closed. Try again in a moment.",
    RETURNING: "The game folder is being put back to its state at setup. Wait for it to finish.",
}
_REFUSAL_BY_UNKNOWN: Final = "The game is still being started or closed. Try again in a moment."
READY_TIMEOUT: Final = 300.0
POLL_SECONDS: Final = 1.0
_WAIT_PERCENT_START: Final = 10
_WAIT_PERCENT_SPAN: Final = 60
_FOLDER_TIMEOUT: Final = 300.0
# Where the client files of SPT 5.0 lie in the progress of a launch: between the
# mod set and the server, and between the profiles of a host and the sign-in.
_CLIENT_FILES_LOCAL: Final = (4, 5)
_CLIENT_FILES_ON_HOST: Final = (40, 80)
# Between the sign-in and the start of the game, for SPT 5.0.
_BUNDLES: Final = (80, 95)
class LaunchStep(StrEnum):
    """The phases a launch reports progress for."""

    MODSET = "modset"
    CLIENT_FILES = "client-files"
    SERVER = "server"
    WAITING = "waiting"
    HOST = "host"
    LOGIN = "login"
    BUNDLES = "bundles"
    CLIENT = "client"
    DONE = "done"


@dataclass(frozen=True)
class LaunchResult:
    """What one launch started.

    ``server_pid`` is ``0`` when a server that was already running got used
    instead of a new one, which ``server_started`` reports.
    """

    profile_id: str
    nickname: str
    server_pid: int
    client_pid: int
    server_started: bool
def launch_profile(
    path: Path,
    profile_id: str,
    stop_server_on_exit: bool = True,
    progress: Progress | None = None,
    *,
    fika_host: str = "",
    ready_timeout: float = READY_TIMEOUT,
    poll_seconds: float = POLL_SECONDS,
    request_timeout: float = sptserver.REQUEST_TIMEOUT,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> LaunchResult:
    """Start the game at ``path`` with the player profile ``profile_id``.

    Starts the SPT server unless one is already answering, waits until it does,
    signs the profile in and starts the game. Both processes outlive this call;
    each is remembered as soon as it is started so :func:`launch_status` and
    :func:`stop_game` find it again. A server an earlier launch started is used
    again when it answers and replaced when it does not. When
    ``stop_server_on_exit`` is set and sptmod started the server, now or in an
    earlier launch, it is closed once the game closes.

    A launch that fails or is interrupted closes everything it started and
    puts back what was remembered before it, so a server that was already
    running stays as it was.

    With ``fika_host`` the game is played on another player's server instead:
    nothing is started locally, the profile and its player name come from that
    server, and only the game itself runs here. A server sptmod left running
    here stays remembered, so it can still be closed.

    Args:
        path: The game directory.
        profile_id: The profile to play, named by its file name without the
            extension.
        stop_server_on_exit: Close the server when the game closes.
        progress: Optional callback for the four phases of the launch.
        fika_host: Base URL of the Fika host to play on; empty to play on the
            server of this installation.
        ready_timeout: Seconds to wait for the server to answer.
        poll_seconds: Seconds between two questions to the server.
        request_timeout: Seconds one question to the server may take.
        sleep: Sleep function, injected for testing.
        clock: Monotonic clock, injected for testing.

    Returns:
        The profile, its player name and the started processes.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory.
        GameRunningError: The game is already running.
        ServerPortBusyError: Another program holds the server's address.
        FikaHostUnreachableError: The Fika host does not answer as an SPT
            server.
        LoginFailedError: The server does not know the profile.
        LauncherSettingsError: The settings of the official SPT launcher are
            missing or unusable, or for SPT 5.0 something the game needs on
            Linux cannot be found.
        OperationInProgressError: Another operation did not finish in time, so
            the game files of SPT 5.0 could not be patched.
        LaunchError: The game files of SPT 5.0 do not fit or cannot be patched,
            a program or the .NET the server needs is missing, could not be started, the server
            did not answer in time, the launch was stopped while it ran, the
            host knows no such profile, another launch is already in progress,
            the programs of an earlier one are still being closed, or what was
            started could not be noted in the game directory.
    """
    layout = detect_layout(path)
    with launch_lock(path, LAUNCHING):
        return _launch(
            path,
            layout,
            profile_id,
            stop_server_on_exit,
            progress,
            fika_host=fika_host,
            ready_timeout=ready_timeout,
            poll_seconds=poll_seconds,
            request_timeout=request_timeout,
            sleep=sleep,
            clock=clock,
        )


def _launch(
    path: Path,
    layout: GameLayout,
    profile_id: str,
    stop_server_on_exit: bool,
    progress: Progress | None,
    *,
    fika_host: str,
    ready_timeout: float,
    poll_seconds: float,
    request_timeout: float,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> LaunchResult:
    """Run one launch while the launch lock is held."""
    running = game_dir.game_processes()
    _refuse_running_client(running)
    if fika_host:
        return _launch_on_host(
            path,
            layout,
            profile_id,
            stop_server_on_exit,
            progress,
            fika_host=fika_host,
            request_timeout=request_timeout,
        )
    previous = read_state(path)
    username, nickname = _profile_login(layout, profile_id)
    # The profile id is the login token, so only the player name is logged.
    log(path, f"Starting the game for {nickname}.")

    base_url = sptserver.server_base_url(layout)
    answer = sptserver.probe(base_url, request_timeout)
    if answer == "foreign":
        raise ServerPortBusyError(_port_busy_message(base_url))

    own_server = _own_server(previous)
    server_started = answer == "free" or (answer == "timeout" and own_server is not None)
    _prepare_spt5(layout, progress, _CLIENT_FILES_LOCAL, starts_server=server_started)
    if read_state(path) != previous:
        raise LaunchError("The launch was stopped.")
    state = LaunchState(profile_id=profile_id, stop_server_on_exit=stop_server_on_exit)
    with _undone_on_failure(path, previous) as started:
        if server_started:
            _report(progress, LaunchStep.SERVER, 5, "Starting the server")
            if own_server is not None:
                log(path, "The SPT server sptmod started earlier does not answer, so it is replaced.")
                terminate(own_server)
            server = spawn_server(layout)
            started.append(server)
            state = replace(state, server=server, server_started_by_sptmod=True)
            _note(path, state)
            _wait_for_server(
                path,
                base_url,
                server,
                progress,
                ready_timeout=ready_timeout,
                poll_seconds=poll_seconds,
                request_timeout=request_timeout,
                sleep=sleep,
                clock=clock,
            )
        else:
            log(path, "The SPT server was already answering, so it is reused.")
            state = replace(
                state,
                server=own_server or running_ref(running, "server"),
                server_started_by_sptmod=own_server is not None,
            )
            _note(path, state)

        _report(progress, LaunchStep.LOGIN, 80, f"Signing in as {nickname}")
        if not sptserver.login(base_url, username, request_timeout):
            log(path, f"The SPT server refused to sign {nickname} in.")
            raise LoginFailedError(
                f"The SPT server does not know the profile {nickname}. "
                f"Start the official SPT launcher once to create it."
            )

        log(path, f"The SPT server signed {nickname} in.")
        _fetch_bundles(layout, base_url, progress)
        _report(progress, LaunchStep.CLIENT, 95, "Starting the game")
        client = _start_client(layout, base_url, state, started)
        _report(progress, LaunchStep.DONE, 100, _starting_message(path))
    return LaunchResult(
        profile_id=profile_id,
        nickname=nickname,
        server_pid=state.server.pid if state.server is not None else 0,
        client_pid=client.pid,
        server_started=server_started,
    )


def _launch_on_host(
    path: Path,
    layout: GameLayout,
    profile_id: str,
    stop_server_on_exit: bool,
    progress: Progress | None,
    *,
    fika_host: str,
    request_timeout: float,
) -> LaunchResult:
    """Start the game on the server of another player.

    Nothing is started here besides the game: the profile, its player name and
    the sign-in all belong to the host, and the game is pointed at it.
    """
    _report(progress, LaunchStep.HOST, 5, f"Contacting the host at {fika_host}")
    log(path, f"Connecting to the host at {fika_host}.")
    answer = sptserver.probe(fika_host, request_timeout)
    if answer != "spt":
        raise FikaHostUnreachableError(_host_message(answer, fika_host))

    _report(progress, LaunchStep.HOST, 40, "Reading the profiles on the host")
    profile = _host_profile(fika_host, profile_id, request_timeout)
    _prepare_spt5(layout, progress, _CLIENT_FILES_ON_HOST, starts_server=False)

    _report(progress, LaunchStep.LOGIN, 80, f"Signing in as {profile.nickname}")
    if not sptserver.login(fika_host, profile.username, request_timeout):
        raise LoginFailedError(
            f"The host at {fika_host} did not accept the profile "
            f"{profile.nickname}. Profiles that need a password cannot be used."
        )
    log(path, f"The host signed {profile.nickname} in.")
    _fetch_bundles(layout, fika_host, progress)

    _report(progress, LaunchStep.CLIENT, 95, "Starting the game")
    previous = read_state(path)
    own_server = _own_server(previous)
    state = LaunchState(
        profile_id=profile_id,
        stop_server_on_exit=stop_server_on_exit,
        server=own_server,
        server_started_by_sptmod=own_server is not None,
        mode=CLIENT_MODE,
    )
    with _undone_on_failure(path, previous) as started:
        _note(path, state)
        client = _start_client(layout, fika_host, state, started)
        _report(progress, LaunchStep.DONE, 100, _starting_message(path))
    return LaunchResult(
        profile_id=profile_id,
        nickname=profile.nickname,
        server_pid=0,
        client_pid=client.pid,
        server_started=False,
    )


def _prepare_spt5(
    layout: GameLayout, progress: Progress | None, percents: tuple[int, int], *, starts_server: bool
) -> None:
    """Make a folder of SPT 5.0 ready to be launched, before anything is started.

    The folder is held while the game files are patched, so that no change of
    SPT swaps the patches meanwhile. ``percents`` is where that step begins and
    ends in the progress of the launch.

    Raises:
        LauncherSettingsError: Something the game needs on Linux is missing.
        OperationInProgressError: Another operation did not finish in time.
        LaunchError: .NET is missing or too old for the server, or the game
            files do not fit or cannot be patched.
    """
    if not layout.is_il2cpp:
        return
    check_spt5_ready(layout, starts_server=starts_server)
    report = _as_step(progress, LaunchStep.CLIENT_FILES, percents)
    root = layout.root
    try:
        handle = acquire_lock(root / LOCK_FILE_NAME, LAUNCHING, report, _FOLDER_TIMEOUT, POLL_SECONDS)
    except OSError as error:
        raise LaunchError(f"{root} cannot be written: {error}") from error
    try:
        if prepare_client_files(layout, report):
            log(root, "The game files were patched for this SPT version.")
    finally:
        release_lock(handle)


def _fetch_bundles(layout: GameLayout, base_url: str, progress: Progress | None) -> None:
    """Fetch the mod files of the server that are missing here, which the client of SPT 5.0 no longer does.

    Raises:
        LaunchError: They cannot be listed, fetched or stored.
    """
    if layout.is_il2cpp:
        fetch_bundles(layout, base_url, _as_step(progress, LaunchStep.BUNDLES, _BUNDLES))


def _as_step(progress: Progress | None, name: LaunchStep, percents: tuple[int, int]) -> Progress:
    """Return a callback that reports work of its own as the step ``name`` of the launch, between ``percents``."""
    first, last = percents

    def report(step: str, percent: int, message: str) -> None:
        del step
        _report(progress, name, first + percent * (last - first) // 100, message)

    return report


def _starting_message(path: Path) -> str:
    """Return the closing progress message, which warns of a start that takes long."""
    if files_missing(path):
        return (
            "The game is starting. The first start after setting up or updating SPT takes several minutes. "
            "Do not close the game."
        )
    return "The game is starting"


def _host_profile(
    base_url: str, profile_id: str, request_timeout: float
) -> sptserver.RemoteProfile:
    """Return the profile ``profile_id`` among the ones the host offers.

    Raises:
        LaunchError: The host offers no profile with that id.
    """
    for profile in sptserver.host_profiles(base_url, request_timeout):
        if profile.profile_id == profile_id:
            return profile
    raise LaunchError(
        f"The host at {base_url} has no profile with this id. "
        f"Pick one of the host's profiles."
    )


def _host_message(answer: sptserver.PortState, base_url: str) -> str:
    """Return why the host at ``base_url`` cannot be played on."""
    if answer == "free":
        return (
            f"No SPT server answers at {base_url}. Ask the host to start "
            f"their server, then try again."
        )
    if answer == "timeout":
        return (
            f"The SPT server at {base_url} did not answer in time. Check the "
            f"address and the connection to the host."
        )
    return (
        f"Something at {base_url} answered, but it is not an SPT server. "
        f"Check the address."
    )


@contextmanager
def _undone_on_failure(path: Path, previous: LaunchState) -> Generator[list[ProcessRef]]:
    """Close every process the block adds to the list when the block fails.

    An interrupt counts as a failure. ``previous`` is remembered again
    afterwards, so nothing of the failed launch is. When :func:`stop_game`
    cleared the notes in the meantime, nothing is remembered.
    """
    started: list[ProcessRef] = []
    try:
        yield started
    except BaseException:
        log(path, "The launch did not succeed, so everything it started is closed.")
        for process in reversed(started):
            terminate(process)
        if LaunchState() in (previous, read_state(path)):
            clear_state(path)
        else:
            with suppress(OSError):
                write_state(path, previous)
        raise


def _note(path: Path, state: LaunchState) -> None:
    """Remember what a launch started so far.

    Raises:
        LaunchError: It could not be noted in the game directory.
    """
    try:
        write_state(path, state)
    except OSError as error:
        raise LaunchError(
            f"sptmod cannot note what it started in {path}: {error}. "
            f"Everything this launch started was closed again."
        ) from error


def _start_client(
    layout: GameLayout, base_url: str, state: LaunchState, started: list[ProcessRef]
) -> ProcessRef:
    """Start the game, remember it and hand the launch over to its own watcher.

    ``state`` is what the launch noted so far.

    Raises:
        LaunchError: The launch was stopped in the meantime, or the game could
            not be started or noted.
    """
    path = layout.root
    client = spawn_client(layout, state.profile_id, base_url, spt5=layout.is_il2cpp)
    started.append(client)
    server_gone = state.server_started_by_sptmod and live_ref(state.server) is None
    if server_gone or read_state(path) != state:
        raise LaunchError("The launch was stopped.")
    state = replace(state, client=client)
    _note(path, state)
    watcher = spawn_watcher(path)
    started.append(watcher)
    _note(path, replace(state, watcher=watcher))
    return client


def _own_server(state: LaunchState) -> ProcessRef | None:
    """Return the running server of ``state`` when sptmod started it."""
    return live_ref(state.server) if state.server_started_by_sptmod else None


def _refuse_running_client(running: Sequence[GameProcess]) -> None:
    """Refuse to start a second game; a running server is reused instead."""
    names = [process.name for process in running if process.kind == "client"]
    if names:
        raise GameRunningError(
            f"The game is already running ({', '.join(names)}). Close it first."
        )


def _profile_login(layout: GameLayout, profile_id: str) -> tuple[str, str]:
    """Return the account name and the player name of one profile file."""
    if profile_id in {"", ".", ".."} or "/" in profile_id or "\\" in profile_id:
        raise LaunchError(f"The player profile {profile_id} cannot be read.")
    profile_file = layout.root / layout.profiles_dir / f"{profile_id}.json"
    try:
        payload: Json = json.loads(profile_file.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise LaunchError(
            f"The player profile {profile_id} cannot be read: {error}"
        ) from error
    info = payload.get("info") if isinstance(payload, dict) else None
    username = info.get("username") if isinstance(info, dict) else None
    if not isinstance(username, str) or not username:
        raise LaunchError(
            f"The player profile {profile_id} carries no account name, "
            f"so the SPT server cannot sign it in."
        )
    return username, _nickname(payload, username)


def _nickname(payload: Json, fallback: str) -> str:
    """Return the player name of a parsed profile, or ``fallback``."""
    node: Json = payload
    for key in ("characters", "pmc", "Info", "Nickname"):
        node = node.get(key) if isinstance(node, dict) else None
    return node if isinstance(node, str) and node else fallback
def _wait_for_server(
    path: Path,
    base_url: str,
    server: ProcessRef,
    progress: Progress | None,
    *,
    ready_timeout: float,
    poll_seconds: float,
    request_timeout: float,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> None:
    """Ask the freshly started server until it answers, or give up.

    The server opens its port and closes it again at once before it really
    listens, which looks like another program for one question. Only two such
    answers in a row mean that another program holds the port.
    """
    started = clock()
    polls = 0
    previous_answer = ""
    _report(progress, LaunchStep.WAITING, _WAIT_PERCENT_START, "Waiting for the server")
    while True:
        answer = sptserver.probe(base_url, request_timeout)
        polls += 1
        if answer != "free":
            _log_readiness(path, polls, clock() - started, answer)
        if not game_dir.process_alive(server.pid, server.started_at):
            _log_readiness(path, polls, clock() - started, "nothing, the server had stopped")
            raise LaunchError(
                "The SPT server stopped right after it was started. "
                "Start it once yourself to see what it reports."
            )
        if answer == "spt":
            return
        if answer == previous_answer == "foreign":
            raise ServerPortBusyError(_port_busy_message(base_url))
        previous_answer = answer
        elapsed = clock() - started
        if elapsed >= ready_timeout:
            _log_readiness(path, polls, elapsed, "nothing at all")
            raise LaunchError(
                f"The SPT server did not answer within {int(ready_timeout)} "
                f"seconds. Start it once yourself to see what it reports."
            )
        percent = _WAIT_PERCENT_START + int(
            _WAIT_PERCENT_SPAN * elapsed / ready_timeout
        )
        _report(progress, LaunchStep.WAITING, percent, "Waiting for the server")
        sleep(poll_seconds)


def _log_readiness(path: Path, polls: int, seconds: float, answer: str) -> None:
    """Note how often and how long the SPT server was asked, and what it said."""
    log(
        path,
        f"Checks for the SPT server: {polls}, seconds waited: {seconds:.0f}, "
        f"last answer: {answer}.",
    )


def _port_busy_message(base_url: str) -> str:
    """Name the address a stranger holds, in a way a player can act on."""
    return (
        f"Port {base_url.rsplit(':', 1)[-1]} is already in use by another "
        f"program that is not the SPT server. Close that program and try again."
    )
def _report(progress: Progress | None, step: str, percent: int, message: str) -> None:
    """Report one launch phase when the caller asked for progress."""
    if progress is not None:
        progress(step, percent, message)

@contextmanager
def launch_lock(path: Path, operation: str) -> Generator[None]:
    """Keep every other launch at ``path`` out while the block runs.

    ``operation`` is :data:`LAUNCHING`, :data:`CLOSING` or :data:`RETURNING`
    and decides what a launch that is refused in the meantime says. Whoever
    needs the lock of the folder as well takes it after this one. When the lock file cannot be
    read, the refusal claims neither.

    Raises:
        LaunchError: Another launch is running, the programs of an earlier one
            are still being closed, the folder goes back to its setup, or the lock file cannot be written.
    """
    try:
        handle = acquire_lock(path / LAUNCH_LOCK_FILE_NAME, operation, None, 0.0, 0.0)
    except OperationInProgressError as error:
        raise LaunchError(_REFUSALS.get(error.operation, _REFUSAL_BY_UNKNOWN)) from error
    except OSError as error:
        raise LaunchError(f"{path} cannot be written: {error}") from error
    try:
        yield
    finally:
        release_lock(handle)
