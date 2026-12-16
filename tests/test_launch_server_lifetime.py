"""Tests for how long the SPT server of a launch lives, and who may close it.

Covers launches that fail after they started the server, launches that are
killed, a server that outlives its game, a second launch taking over from the
first, and how the process watching the game is started.

Server and game are the stub programs of ``fake_launchable_dir``: real
processes that never open a socket. Every answer of the server is simulated
through respx, except for the launches that run in a process of their own,
which ask a port nothing listens on.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import chain, repeat
from pathlib import Path
from typing import Any

import httpx
import psutil
import pytest
import respx

from fixture_types import SpawnSleeper
from fixtures_launch import LaunchableGameDir, process_ref, stub_dump, write_launch_state
from launch_helpers import alive, login_ok, pong_route, running_in, wait_until, while_the_game_starts
from sptmod.core import game_dir
from sptmod.core.errors import (
    LaunchError,
    LauncherSettingsError,
    LoginFailedError,
    ServerPortBusyError,
    SptmodError,
)
from sptmod.core.game_dir import GameProcess
from sptmod.core.launch import (
    LAUNCH_LOG_FILE_NAME,
    LAUNCH_STATE_FILE_NAME,
    LaunchStatus,
    launch_profile,
    launch_status,
    stop_game,
)
from sptmod.core.models import Progress
from sptmod.core.sptserver import LOGIN_PATH, PING_PATH

# Some tests wait for a real watcher, which looks at the game every three seconds.
pytestmark = pytest.mark.timeout(20)

_WATCHER_TIMEOUT = 10.0


def _end(pid: int) -> None:
    """Kill a process this test run started and wait until it is gone."""
    process = psutil.Process(pid)
    process.kill()
    process.wait(timeout=4)


def _live_ref(process: subprocess.Popen[bytes], *, started_by_sptmod: bool) -> dict[str, Any]:
    """Note a running server the way a launch does."""
    started_at = psutil.Process(process.pid).create_time()
    return process_ref(process.pid, started_at, started_by_sptmod=started_by_sptmod)


def _log_text(root: Path) -> str:
    """Return the launch log of a game directory, empty when there is none."""
    log_file = root / LAUNCH_LOG_FILE_NAME
    return log_file.read_text(encoding="utf-8") if log_file.exists() else ""


def _watcher_pid(root: Path) -> int:
    """Return the number of the watcher the last launch noted."""
    pid: int = json.loads((root / LAUNCH_STATE_FILE_NAME).read_text(encoding="utf-8"))["watcher"]["pid"]
    return pid


def _refuse(_request: httpx.Request) -> httpx.Response:
    """Answer like a port nothing listens on."""
    raise httpx.ConnectError("refused")


def _answers_once_started(
    router: respx.MockRouter,
    while_starting: Callable[[], None] = lambda: None,
    before: type[httpx.TransportError] = httpx.ConnectError,
) -> None:
    """Answer from the third ping on.

    The first ping is the question whether a server runs already and fails
    with ``before``. The second is the first one to the server just started
    and is refused; ``while_starting`` runs then.
    """
    pings = 0

    def _ping(request: httpx.Request) -> httpx.Response:
        nonlocal pings
        pings += 1
        if pings == 1:
            raise before("no answer")
        if pings == 2:
            while_starting()
        return _refuse(request) if pings == 2 else httpx.Response(200, json={"Response": "Pong!"})

    router.get(PING_PATH).mock(side_effect=_ping)


# --------------------------------------------------------------------------
# A launch that fails
# --------------------------------------------------------------------------


def _server_never_answers(_game: LaunchableGameDir, router: respx.MockRouter) -> None:
    """Let nothing ever answer on the server's port."""
    router.get(PING_PATH).mock(side_effect=_refuse)


def _stranger_takes_the_port(_game: LaunchableGameDir, router: respx.MockRouter) -> None:
    """Let another program answer every question once the server was started."""
    stranger = httpx.Response(200, json={"Response": "someone-else"})
    router.get(PING_PATH).mock(side_effect=chain([httpx.ConnectError("refused")], repeat(stranger)))


def _sign_in_refused(_game: LaunchableGameDir, router: respx.MockRouter) -> None:
    """Let the server not know the profile."""
    router.put(LOGIN_PATH).respond(200, json={"Response": False})


def _sign_in_unanswered(_game: LaunchableGameDir, router: respx.MockRouter) -> None:
    """Let the server take the sign-in and never answer it."""
    router.put(LOGIN_PATH).mock(side_effect=httpx.ReadTimeout("slow"))


def _no_launcher_settings(game: LaunchableGameDir, _router: respx.MockRouter) -> None:
    """Remove the settings the official launcher writes."""
    game.launcher_settings_file.unlink()


def _no_umu(game: LaunchableGameDir, _router: respx.MockRouter) -> None:
    """Remove the program the launcher settings name."""
    game.umu_path.unlink()


def _no_game_program(game: LaunchableGameDir, _router: respx.MockRouter) -> None:
    """Remove the game itself."""
    game.client_exe.unlink()


def _wrapper_exits(game: LaunchableGameDir, _router: respx.MockRouter) -> None:
    """Let the program hosting the game end with an error at once."""
    game.umu_path.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")


@dataclass(frozen=True)
class _Failure:
    """One thing that breaks a launch after it started the server."""

    arrange: Callable[[LaunchableGameDir, respx.MockRouter], None]
    error: type[SptmodError]
    ready_timeout: float = 300.0


_NEVER_ANSWERS = _Failure(_server_never_answers, LaunchError, ready_timeout=0.0)
_PORT_TAKEN = _Failure(_stranger_takes_the_port, ServerPortBusyError)
_AFTER_THE_SERVER_ANSWERED = [
    pytest.param(_Failure(_sign_in_refused, LoginFailedError), id="sign-in-refused"),
    pytest.param(_Failure(_sign_in_unanswered, LaunchError), id="sign-in-unanswered"),
    pytest.param(_Failure(_no_launcher_settings, LauncherSettingsError), id="launcher-settings-missing"),
    pytest.param(_Failure(_no_umu, LaunchError), id="umu-missing"),
    pytest.param(_Failure(_no_game_program, LaunchError), id="game-missing"),
    pytest.param(_Failure(_wrapper_exits, LaunchError), id="wrapper-exits-at-once"),
]


def _assert_nothing_is_left(root: Path) -> None:
    """Assert that a launch started the server, and that nothing of it remains.

    The log proves the server was started; without that a launch failing
    earlier would pass as one that cleaned up.
    """
    assert "Starting the SPT server" in _log_text(root)
    assert not running_in(root)
    status = launch_status(root)
    assert (status.server_running, status.client_running) == (False, False)
    assert (status.server_stoppable, status.client_stoppable) == (False, False)


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(_NEVER_ANSWERS, id="server-never-answers"),
        pytest.param(_PORT_TAKEN, id="another-program-answers"),
        *_AFTER_THE_SERVER_ANSWERED,
    ],
)
def test_a_failed_launch_closes_the_server_it_started(
    fake_launchable_dir: LaunchableGameDir, failure: _Failure
) -> None:
    """Whatever breaks a launch, the server it started is gone when the error arrives.

    The player sees no game and has no reason to look for a server, so the
    launch has to close it itself, before it reports and not some time later.
    """
    d = fake_launchable_dir
    with respx.mock(base_url=d.base_url, assert_all_called=False) as router:
        _answers_once_started(router)
        login_ok(router)
        failure.arrange(d, router)

        with pytest.raises(failure.error):
            launch_profile(d.root, d.profile_id, poll_seconds=0.0, ready_timeout=failure.ready_timeout)

    _assert_nothing_is_left(d.root)


def _at_step(wanted: str, action: Callable[[], None]) -> Progress:
    """Return a progress callback that runs ``action`` at one step of the launch."""

    def _progress(step: str, percent: int, message: str) -> None:
        del percent, message
        if step == wanted:
            action()

    return _progress


def _raise_at(step: str, error: type[BaseException]) -> Progress:
    """Return a progress callback that raises ``error`` at one step of the launch."""

    def _fail() -> None:
        raise error("the caller is gone")

    return _at_step(step, _fail)


@pytest.mark.parametrize(
    ("step", "error"),
    [
        pytest.param("waiting", RuntimeError, id="callback-fails-while-waiting"),
        pytest.param("login", RuntimeError, id="callback-fails-at-the-sign-in"),
        pytest.param("client", RuntimeError, id="callback-fails-before-the-game"),
        pytest.param("done", RuntimeError, id="callback-fails-after-the-game-started"),
        pytest.param("waiting", KeyboardInterrupt, id="interrupt-while-waiting"),
        pytest.param("done", KeyboardInterrupt, id="interrupt-after-the-game-started"),
    ],
)
def test_a_launch_its_caller_breaks_off_closes_everything_it_started(
    fake_launchable_dir: LaunchableGameDir, step: str, error: type[BaseException]
) -> None:
    """An error or an interrupt out of the progress callback ends the launch cleanly.

    The caller gets its own exception back unchanged. By the last step the
    game and its watcher run as well, and they have to go with the server.
    """
    d = fake_launchable_dir
    with respx.mock(base_url=d.base_url, assert_all_called=False) as router:
        _answers_once_started(router)
        login_ok(router)

        with pytest.raises(error, match="the caller is gone"):
            launch_profile(d.root, d.profile_id, progress=_raise_at(step, error), poll_seconds=0.0)

    _assert_nothing_is_left(d.root)


def test_a_launch_interrupted_between_two_questions_closes_the_server(
    fake_launchable_dir: LaunchableGameDir,
) -> None:
    """An interrupt while the launch sleeps closes the server it waits for.

    Nothing answers, and the injected sleep raises like Ctrl+C does there,
    which is where a launch spends nearly all of its time.
    """

    def _interrupted(_seconds: float) -> None:
        raise KeyboardInterrupt

    d = fake_launchable_dir
    with respx.mock(base_url=d.base_url, assert_all_called=False) as router:
        _server_never_answers(d, router)

        with pytest.raises(KeyboardInterrupt):
            launch_profile(d.root, d.profile_id, sleep=_interrupted)

    _assert_nothing_is_left(d.root)


@pytest.mark.parametrize(
    "unwritable_from",
    [
        pytest.param("server", id="before-the-server-starts"),
        pytest.param("client", id="before-the-game-starts"),
    ],
)
def test_a_launch_that_cannot_be_noted_closes_what_it_started(
    fake_launchable_dir: LaunchableGameDir, unwritable_from: str
) -> None:
    """A launch that cannot write its notes leaves neither server nor game running.

    The notes are replaced by a folder right before the server or the game
    starts. Programs sptmod has no note of could never be closed from the app.
    """
    d = fake_launchable_dir
    state_file = d.root / LAUNCH_STATE_FILE_NAME

    def _block_notes() -> None:
        state_file.unlink(missing_ok=True)
        state_file.mkdir()

    with respx.mock(base_url=d.base_url, assert_all_called=False) as router:
        _answers_once_started(router)
        login_ok(router)

        with pytest.raises(LaunchError):
            launch_profile(
                d.root, d.profile_id, progress=_at_step(unwritable_from, _block_notes), poll_seconds=0.0
            )

    _assert_nothing_is_left(d.root)


def _assert_server_is_still_stoppable(root: Path, server: subprocess.Popen[bytes]) -> None:
    """Assert that only ``server`` is reported and that stopping closes it."""
    assert server.poll() is None
    status = launch_status(root)
    assert (status.server_pid, status.server_stoppable) == (server.pid, True)
    assert (status.client_running, status.client_stoppable) == (False, False)
    assert stop_game(root).server_stopped is True
    server.wait(timeout=4)


@pytest.mark.parametrize("failure", _AFTER_THE_SERVER_ANSWERED)
def test_a_failed_launch_keeps_a_server_that_ran_before_it(
    fake_launchable_dir: LaunchableGameDir, spawn_sleeper: SpawnSleeper, failure: _Failure
) -> None:
    """A launch that fails on a server left from an earlier one changes nothing about it.

    sptmod started that server earlier and the player kept it on purpose, so
    it keeps running and can still be closed from the app.
    """
    d = fake_launchable_dir
    server = spawn_sleeper()
    write_launch_state(d.root, stop_server_on_exit=False, server=_live_ref(server, started_by_sptmod=True))

    with respx.mock(base_url=d.base_url, assert_all_called=False) as router:
        pong_route(router)
        login_ok(router)
        failure.arrange(d, router)

        with pytest.raises(failure.error):
            launch_profile(d.root, d.profile_id)

    _assert_server_is_still_stoppable(d.root, server)


def test_a_launch_broken_off_after_the_game_started_keeps_a_server_that_ran_before_it(
    fake_launchable_dir: LaunchableGameDir, spawn_sleeper: SpawnSleeper
) -> None:
    """The last possible failure closes the new game and keeps the older server noted.

    By then the launch has written its own notes over the earlier ones, so
    this is where the older server is forgotten most easily.
    """
    d = fake_launchable_dir
    server = spawn_sleeper()
    write_launch_state(d.root, stop_server_on_exit=False, server=_live_ref(server, started_by_sptmod=True))

    with respx.mock(base_url=d.base_url, assert_all_called=False) as router:
        pong_route(router)
        login_ok(router)

        with pytest.raises(RuntimeError):
            launch_profile(d.root, d.profile_id, progress=_raise_at("done", RuntimeError))

    assert not running_in(d.root)
    _assert_server_is_still_stoppable(d.root, server)


@pytest.mark.parametrize("reused", [False, True], ids=["new-server", "reused-server"])
@pytest.mark.parametrize("moment", ["login", "client", "game-starting"])
def test_stopping_during_a_launch_ends_the_launch(
    fake_launchable_dir: LaunchableGameDir, spawn_sleeper: SpawnSleeper, moment: str, reused: bool
) -> None:
    """Stop the game after the server answered and before the game is noted.

    The stop closes the server, and the game of the launch would run without
    one and without a note. The launch has to fail and close its game, and
    nothing may be left to stop, also where the server was an earlier one.
    """
    d = fake_launchable_dir
    if reused:
        server = _live_ref(spawn_sleeper(), started_by_sptmod=True)
        write_launch_state(d.root, stop_server_on_exit=False, server=server)
    stopped: list[bool] = []

    def _stop() -> None:
        stopped.append(stop_game(d.root).server_stopped)

    progress = while_the_game_starts(d.root, _stop) if moment == "game-starting" else _at_step(moment, _stop)
    with respx.mock(base_url=d.base_url, assert_all_called=False) as router:
        if reused:
            pong_route(router)
        else:
            _answers_once_started(router)
        login_ok(router)

        with pytest.raises(LaunchError):
            launch_profile(d.root, d.profile_id, progress=progress, poll_seconds=0.0)

    assert stopped == [True]
    assert not running_in(d.root)
    assert launch_status(d.root) == LaunchStatus(
        False, False, 0, 0, "", server_stoppable=False, client_stoppable=False
    )
    assert stop_game(d.root).message == "sptmod did not start a game here, so there is nothing to close."


# --------------------------------------------------------------------------
# A launch that is killed, or still running
# --------------------------------------------------------------------------

# Launches like the app does, in a process that can be killed. It says when it
# starts waiting, which is after the server was started and did not answer.
_LAUNCH_SCRIPT = """
import sys
import time
from pathlib import Path

from sptmod.core.launch import launch_profile


def wait(_seconds):
    print("waiting", flush=True)
    time.sleep(0.1)


launch_profile(Path(sys.argv[1]), sys.argv[2], sleep=wait)
"""


@dataclass(frozen=True)
class _WaitingLaunch:
    """A launch in a process of its own whose server does not answer yet."""

    process: subprocess.Popen[str]
    server_pid: int
    base_url: str


@pytest.fixture
def waiting_launch(fake_launchable_dir: LaunchableGameDir) -> Iterator[_WaitingLaunch]:
    """Start a launch that waits for its server until it is killed.

    The port is bound without listening on it, so it refuses connections and
    nobody else can take it.
    """
    d = fake_launchable_dir
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port: int = reserved.getsockname()[1]
        config = json.loads(d.http_config_file.read_text(encoding="utf-8"))
        d.http_config_file.write_text(json.dumps(config | {"port": port}), encoding="utf-8")
        argv = [sys.executable, "-c", _LAUNCH_SCRIPT, str(d.root), d.profile_id]
        with subprocess.Popen(argv, stdout=subprocess.PIPE, text=True) as process:
            try:
                assert process.stdout is not None
                assert process.stdout.readline() == "waiting\n"
                wait_until(lambda: "pid" in _dump_or_empty(d.server_binary))
                yield _WaitingLaunch(process, stub_dump(d.server_binary)["pid"], f"https://127.0.0.1:{port}")
            finally:
                process.kill()


def _dump_or_empty(binary: Path) -> dict[str, Any]:
    """Return what a stub noted about itself, empty until it has done so."""
    try:
        return stub_dump(binary)
    except (FileNotFoundError, ValueError):
        return {}


def test_a_server_is_noted_before_it_answers(fake_launchable_dir: LaunchableGameDir) -> None:
    """The server can be closed from the app while the launch still waits for it.

    The status is read while the first question to the new server is being
    asked. A server noted only once the game runs is lost when the launch is
    killed in between.
    """
    d = fake_launchable_dir
    seen: list[LaunchStatus] = []
    with respx.mock(base_url=d.base_url, assert_all_called=False) as router:
        _answers_once_started(router, lambda: seen.append(launch_status(d.root)))
        login_ok(router)

        result = launch_profile(d.root, d.profile_id, poll_seconds=0.0)

    assert [(status.server_pid, status.server_stoppable) for status in seen] == [(result.server_pid, True)]
    assert [status.client_running for status in seen] == [False]


def test_the_server_of_a_killed_launch_can_be_stopped(
    fake_launchable_dir: LaunchableGameDir, waiting_launch: _WaitingLaunch
) -> None:
    """Kill a launch while it waits, then close what it left behind.

    The server outlives the launch by design. It is reported as one sptmod
    can close, and closing it ends it.
    """
    root = fake_launchable_dir.root
    waiting_launch.process.kill()
    waiting_launch.process.wait(timeout=4)

    status = launch_status(root)
    stopped = stop_game(root)

    assert (status.server_pid, status.server_stoppable) == (waiting_launch.server_pid, True)
    assert stopped.server_stopped is True
    assert not alive(waiting_launch.server_pid)


def test_the_launch_after_a_killed_one_uses_its_server(
    fake_launchable_dir: LaunchableGameDir, waiting_launch: _WaitingLaunch
) -> None:
    """Kill a launch while it waits, let its server answer, and launch again.

    The killed launch could not tidy up its lock, which must not block this
    one. Its server is used instead of a second one and stays stoppable.
    """
    d = fake_launchable_dir
    waiting_launch.process.kill()
    waiting_launch.process.wait(timeout=4)

    with respx.mock(base_url=waiting_launch.base_url, assert_all_called=False) as router:
        pong_route(router)
        login_ok(router)
        result = launch_profile(d.root, d.profile_id)

    assert (result.server_started, result.server_pid) == (False, waiting_launch.server_pid)
    assert launch_status(d.root).server_stoppable is True


def test_a_launch_is_refused_while_another_process_launches(
    fake_launchable_dir: LaunchableGameDir, waiting_launch: _WaitingLaunch
) -> None:
    """A second launch is refused and leaves the running one alone.

    The first launch runs in a process of its own and really holds the lock.
    Its server has to survive the refusal and stay noted.
    """
    d = fake_launchable_dir

    with pytest.raises(LaunchError, match="already in progress"):
        launch_profile(d.root, d.profile_id)

    assert waiting_launch.process.poll() is None
    status = launch_status(d.root)
    assert (status.server_pid, status.server_stoppable) == (waiting_launch.server_pid, True)


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(httpx.ConnectError, id="it-does-not-listen"),
        pytest.param(httpx.ReadTimeout, id="it-accepts-and-stays-silent"),
    ],
)
def test_a_leftover_server_that_does_not_answer_is_replaced(
    fake_launchable_dir: LaunchableGameDir, spawn_sleeper: SpawnSleeper, answer: type[httpx.TransportError]
) -> None:
    """A launch closes the silent server sptmod left behind before it starts its own.

    The leftover either refuses connections or takes them and hangs. It is
    checked at the first question to the new server: two servers would fight
    over the port and the profiles.
    """
    d = fake_launchable_dir
    leftover = spawn_sleeper()
    write_launch_state(d.root, server=_live_ref(leftover, started_by_sptmod=True))
    leftover_alive: list[bool] = []

    with respx.mock(base_url=d.base_url, assert_all_called=False) as router:
        _answers_once_started(router, lambda: leftover_alive.append(alive(leftover.pid)), answer)
        login_ok(router)
        result = launch_profile(d.root, d.profile_id, poll_seconds=0.0)

    assert leftover_alive == [False]
    assert result.server_started is True
    status = launch_status(d.root)
    assert (status.server_pid, status.server_stoppable) == (result.server_pid, True)


def test_a_silent_server_sptmod_never_started_is_not_closed(
    fake_launchable_dir: LaunchableGameDir, spawn_sleeper: SpawnSleeper
) -> None:
    """A launch that finds no answer leaves a server of somebody else running.

    The earlier launch noted the server as one it found, not as one it
    started, so replacing it is not sptmod's to decide.
    """
    d = fake_launchable_dir
    foreign = spawn_sleeper()
    write_launch_state(d.root, server=_live_ref(foreign, started_by_sptmod=False))

    with respx.mock(base_url=d.base_url, assert_all_called=False) as router:
        _answers_once_started(router)
        login_ok(router)
        launch_profile(d.root, d.profile_id, poll_seconds=0.0)

    assert foreign.poll() is None


# --------------------------------------------------------------------------
# A server that outlives its game
# --------------------------------------------------------------------------


def test_a_launch_on_a_server_sptmod_left_running_keeps_it_stoppable(
    fake_launchable_dir: LaunchableGameDir, spawn_sleeper: SpawnSleeper
) -> None:
    """Using a server from an earlier launch does not make it a stranger's.

    The launch reports that it started no server, yet the server is still
    offered for closing, both during the sign-in and once the game runs.
    """
    d = fake_launchable_dir
    server = spawn_sleeper()
    write_launch_state(d.root, stop_server_on_exit=False, server=_live_ref(server, started_by_sptmod=True))
    during: list[LaunchStatus] = []

    progress = _at_step("login", lambda: during.append(launch_status(d.root)))
    with respx.mock(base_url=d.base_url, assert_all_called=False) as router:
        pong_route(router)
        login_ok(router)
        result = launch_profile(d.root, d.profile_id, False, progress)

    assert (result.server_started, result.server_pid) == (False, server.pid)
    stoppable = [(status.server_pid, status.server_stoppable) for status in (*during, launch_status(d.root))]
    assert stoppable == [(server.pid, True)] * 2
    assert stop_game(d.root).server_stopped is True
    server.wait(timeout=4)


def test_a_reused_server_closes_with_the_game_when_the_new_launch_asks_for_it(
    fake_launchable_dir: LaunchableGameDir, spawn_sleeper: SpawnSleeper
) -> None:
    """The setting of the launch being played decides, not the one before it.

    The earlier launch kept its server; this one asks for it to be closed. The
    real watcher of the launch has to do so once the game ends.
    """
    d = fake_launchable_dir
    server = spawn_sleeper()
    write_launch_state(d.root, stop_server_on_exit=False, server=_live_ref(server, started_by_sptmod=True))
    with respx.mock(base_url=d.base_url, assert_all_called=False) as router:
        pong_route(router)
        login_ok(router)
        result = launch_profile(d.root, d.profile_id, True)
    wait_until(lambda: "The game is running." in _log_text(d.root))
    watcher = _watcher_pid(d.root)

    _end(result.client_pid)

    wait_until(lambda: not (alive(server.pid) and alive(watcher)), _WATCHER_TIMEOUT)
    assert not alive(server.pid)


def _gone_server(spawn: SpawnSleeper, _running: subprocess.Popen[bytes]) -> dict[str, Any]:
    """Note a server sptmod started that has ended since."""
    ended = spawn()
    reference = _live_ref(ended, started_by_sptmod=True)
    _end(ended.pid)
    return reference


def _found_server(_spawn: SpawnSleeper, running: subprocess.Popen[bytes]) -> dict[str, Any]:
    """Note the running server as one an earlier launch only found."""
    return _live_ref(running, started_by_sptmod=False)


@pytest.mark.parametrize(
    "note",
    [
        pytest.param(_found_server, id="noted-as-found"),
        pytest.param(_gone_server, id="own-server-ended-since"),
    ],
)
def test_a_server_sptmod_never_started_stays_untouchable(
    fake_launchable_dir: LaunchableGameDir,
    spawn_sleeper: SpawnSleeper,
    monkeypatch: pytest.MonkeyPatch,
    note: Callable[[SpawnSleeper, subprocess.Popen[bytes]], dict[str, Any]],
) -> None:
    """A launch on somebody else's server never offers to close it, nor does it.

    The process table shows a running server sptmod did not start. Neither an
    earlier launch that used it nor the note of a server that has ended since
    may turn it into one of sptmod's own.
    """
    d = fake_launchable_dir
    foreign = spawn_sleeper()
    started_at = psutil.Process(foreign.pid).create_time()
    scanned = GameProcess(pid=foreign.pid, name="SPT.Server.Linux", kind="server", started_at=started_at)
    monkeypatch.setattr(game_dir, "game_processes", lambda: [scanned])
    write_launch_state(d.root, server=note(spawn_sleeper, foreign))

    with respx.mock(base_url=d.base_url, assert_all_called=False) as router:
        pong_route(router)
        login_ok(router)
        launch_profile(d.root, d.profile_id)
    status = launch_status(d.root)
    stopped = stop_game(d.root)

    assert (status.server_pid, status.server_stoppable) == (foreign.pid, False)
    assert stopped.server_stopped is False
    assert foreign.poll() is None


def test_the_watcher_of_an_earlier_launch_leaves_the_next_one_alone(
    fake_launchable_dir: LaunchableGameDir,
) -> None:
    """Launch again right after the game closed, before the first watcher notices.

    The first launch asked for its server to be closed with the game, and the
    second one now plays on that server. Once the first watcher is gone the
    server still runs, and the second launch is still noted.
    """
    d = fake_launchable_dir
    with respx.mock(base_url=d.base_url, assert_all_called=False) as router:
        _answers_once_started(router)
        login_ok(router)
        first = launch_profile(d.root, d.profile_id, True, poll_seconds=0.0)
        wait_until(lambda: "The game is running." in _log_text(d.root))
        first_watcher = _watcher_pid(d.root)

        _end(first.client_pid)
        second = launch_profile(d.root, d.profile_id, True)

    wait_until(lambda: not (alive(first_watcher) and alive(first.server_pid)), _WATCHER_TIMEOUT)
    assert alive(first.server_pid)
    assert launch_status(d.root) == LaunchStatus(
        True,
        True,
        first.server_pid,
        second.client_pid,
        d.profile_id,
        server_stoppable=True,
        client_stoppable=True,
    )


# --------------------------------------------------------------------------
# How the watcher is started
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("frozen", "arguments"),
    [
        pytest.param(True, ["watch"], id="packaged"),
        pytest.param(False, ["-m", "sptmod.watch"], id="from-source"),
    ],
)
def test_the_watcher_is_started_through_the_running_program(
    fake_launchable_dir: LaunchableGameDir,
    monkeypatch: pytest.MonkeyPatch,
    frozen: bool,
    arguments: list[str],
) -> None:
    """The watcher gets a command line the program sptmod runs as understands.

    ``sys.executable`` is a stub that notes its arguments. The packaged
    program is sptmod itself and knows no ``-m``, so it has to be asked through
    a command; from source it is a Python interpreter.
    """
    d = fake_launchable_dir
    program = d.root / "sptmod-program"
    shutil.copy(d.server_binary, program)
    monkeypatch.setattr(sys, "executable", str(program))
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)

    with respx.mock(base_url=d.base_url, assert_all_called=False) as router:
        pong_route(router)
        login_ok(router)
        launch_profile(d.root, d.profile_id)

    wait_until(lambda: "argv" in _dump_or_empty(program))
    assert stub_dump(program)["argv"] == [str(program), *arguments, str(d.root)]


def _has_reader(write_end: int) -> bool:
    """Return whether any process still holds the read end of a pipe."""
    try:
        os.write(write_end, b"x")
    except BrokenPipeError:
        return False
    return True


def test_only_the_watcher_inherits_the_descriptors_of_its_caller(
    fake_launchable_dir: LaunchableGameDir,
) -> None:
    """An inheritable descriptor of the caller reaches the watcher and nobody else.

    An AppImage stays mounted while a process holds its keep-alive descriptor.
    The watcher runs from that mount and needs it after the app was closed;
    server and game do not, and would keep it mounted for no reason. The test
    closes its own read end of a pipe and looks at whether one is left, first
    with the watcher running and then with only server and game.
    """
    d = fake_launchable_dir
    read_end, write_end = os.pipe()
    try:
        os.set_inheritable(read_end, True)
        try:
            with respx.mock(base_url=d.base_url, assert_all_called=False) as router:
                _answers_once_started(router)
                login_ok(router)
                result = launch_profile(d.root, d.profile_id, poll_seconds=0.0)
        finally:
            os.close(read_end)

        assert _has_reader(write_end) is True
        _end(_watcher_pid(d.root))
        assert [alive(pid) for pid in (result.server_pid, result.client_pid)] == [True, True]
        assert _has_reader(write_end) is False
    finally:
        os.close(write_end)
