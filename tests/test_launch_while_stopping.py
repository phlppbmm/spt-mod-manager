"""Tests for launching while the programs of an earlier launch are still being closed.

An SPT server takes a moment to close and answers until it is gone. A launch
in that moment would play on a server that is about to disappear, so it is
refused until everything is closed. That a stop ends a launch whose server has
answered, and that a second launch is refused as one already in progress, is
covered in ``test_launch_server_lifetime.py``.

The server here is a real process that closes only when the test lets it;
what it answers is simulated through respx.
"""

import fcntl
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from threading import Thread
from typing import Any

import httpx
import psutil
import pytest
import respx

from fixture_types import SpawnProcess, SpawnSleeper
from fixtures_launch import LaunchableGameDir, process_ref, write_launch_state
from launch_helpers import login_ok, pong_route, running_in, wait_until
from sptmod.core.errors import LaunchError
from sptmod.core.launch import (
    LAUNCH_LOCK_FILE_NAME,
    LaunchStatus,
    launch_profile,
    launch_status,
    stop_game,
    watch_game,
)
from sptmod.core.sptserver import PING_PATH, PROFILES_PATH

pytestmark = pytest.mark.timeout(20)

HOST = "https://192.0.2.10:6969"

# Says that it is ready and later that it was asked to close, and then runs on
# until it may close.
_SLOW_PROGRAM = """
import signal
import sys
import time
from pathlib import Path

folder = Path(sys.argv[1])


def close(*_):
    (folder / "closing").touch()
    while not (folder / "may-close").exists():
        time.sleep(0.01)
    sys.exit(0)


signal.signal(signal.SIGTERM, close)
(folder / "ready").touch()
while True:
    time.sleep(30)
"""


@dataclass(frozen=True)
class _SlowProgram:
    """A running server or game that closes only once the test lets it."""

    process: subprocess.Popen[bytes]
    folder: Path

    def wait_until_closing(self) -> None:
        """Wait until somebody has asked the program to close."""
        wait_until((self.folder / "closing").exists, timeout=10.0)

    def forget_the_request(self) -> None:
        """Let :meth:`wait_until_closing` wait for the next request to close."""
        (self.folder / "closing").unlink()

    def let_it_close(self) -> None:
        """Let the program end as soon as it was asked to."""
        (self.folder / "may-close").touch()


@pytest.fixture
def slow_program(tmp_path_factory: pytest.TempPathFactory, spawn_process: SpawnProcess) -> _SlowProgram:
    """Start a program that closes slowly and wait until it would notice a request to."""
    folder = tmp_path_factory.mktemp("slow-program")
    process = spawn_process([sys.executable, "-c", _SLOW_PROGRAM, str(folder)])
    wait_until((folder / "ready").exists)
    return _SlowProgram(process, folder)


@pytest.fixture
def slow_server(
    fake_launchable_dir: LaunchableGameDir,
    slow_program: _SlowProgram,
    spawn_sleeper: SpawnSleeper,
) -> _SlowProgram:
    """Note the slow program as a server sptmod started for a game that is gone."""
    game = spawn_sleeper()
    ended_game = _ref(game)
    game.kill()
    game.wait(timeout=4)
    write_launch_state(
        fake_launchable_dir.root,
        profile_id="earlier",
        server=_ref(slow_program.process, started_by_sptmod=True),
        client=ended_game,
    )
    return slow_program


def _ref(process: subprocess.Popen[bytes], *, started_by_sptmod: bool | None = None) -> dict[str, Any]:
    """Note a running process the way a launch does."""
    started_at = psutil.Process(process.pid).create_time()
    return process_ref(process.pid, started_at, started_by_sptmod=started_by_sptmod)


def _launch_here(d: LaunchableGameDir) -> None:
    """Launch on the server of this machine, which still answers."""
    with respx.mock(base_url=d.base_url, assert_all_called=False) as router:
        pong_route(router)
        login_ok(router)
        launch_profile(d.root, d.profile_id)


def _launch_on_a_host(d: LaunchableGameDir) -> None:
    """Launch on the server of another player, which has the same profile."""
    profile = {"profileId": d.profile_id, "username": d.username, "nickname": d.nickname, "hasPassword": False}
    with respx.mock(base_url=HOST, assert_all_called=False) as router:
        pong_route(router)
        router.get(PROFILES_PATH).respond(200, json={"Response": [profile]})
        login_ok(router)
        launch_profile(d.root, d.profile_id, fika_host=HOST)


def _assert_a_new_server_is_started(d: LaunchableGameDir) -> None:
    """Launch with nothing listening any more and assert that server and game start."""
    pings = 0

    def _ping(_request: httpx.Request) -> httpx.Response:
        nonlocal pings
        pings += 1
        if pings == 1:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, json={"Response": "Pong!"})

    with respx.mock(base_url=d.base_url, assert_all_called=False) as router:
        router.get(PING_PATH).mock(side_effect=_ping)
        login_ok(router)
        result = launch_profile(d.root, d.profile_id, poll_seconds=0.0)

    assert result.server_started is True
    status = launch_status(d.root)
    assert (status.server_pid, status.client_pid) == (result.server_pid, result.client_pid)
    assert (status.server_stoppable, status.client_stoppable) == (True, True)


def _stop(root: Path) -> None:
    """Close everything the way the app does."""
    stop_game(root)


def _clean_up_after_the_game(root: Path) -> None:
    """Close everything the way the watcher does once the game is gone."""
    watch_game(root, poll_seconds=0.01, grace_seconds=0.0)


@pytest.mark.parametrize(
    "launch",
    [pytest.param(_launch_here, id="on-this-machine"), pytest.param(_launch_on_a_host, id="on-a-host")],
)
@pytest.mark.parametrize(
    "close",
    [pytest.param(_stop, id="stopped-by-the-player"), pytest.param(_clean_up_after_the_game, id="game-closed")],
)
def test_a_launch_is_refused_until_the_server_has_closed(
    fake_launchable_dir: LaunchableGameDir,
    slow_server: _SlowProgram,
    close: Callable[[Path], None],
    launch: Callable[[LaunchableGameDir], None],
) -> None:
    """Launch while the server of the earlier game closes, and again once it has.

    The server answers to the end, so only sptmod can know that it is going
    away. The first launch says so instead of claiming another launch runs,
    starts nothing and is not noted. The second one gets a server of its own.
    """
    d = fake_launchable_dir
    closing = Thread(target=close, args=(d.root,))
    closing.start()
    try:
        slow_server.wait_until_closing()

        with pytest.raises(LaunchError) as refusal:
            launch(d)

        assert slow_server.process.poll() is None
        assert not running_in(d.root)
    finally:
        slow_server.let_it_close()
        closing.join()

    message = str(refusal.value)
    assert "being closed" in message
    assert "in a moment" in message
    assert "already in progress" not in message
    status = launch_status(d.root)
    assert (status.server_running, status.client_running) == (False, False)
    assert status.profile_id != d.profile_id
    _assert_a_new_server_is_started(d)


def _stop_and_be_killed(root: Path, program: _SlowProgram) -> None:
    """Stop the game from a process of its own and kill that once ``program`` was asked to close."""
    script = "import pathlib, sys; from sptmod.core import launch; launch.stop_game(pathlib.Path(sys.argv[1]))"
    with subprocess.Popen([sys.executable, "-c", script, str(root)]) as stop:
        try:
            program.wait_until_closing()
        finally:
            stop.kill()


def test_a_killed_stop_does_not_block_the_next_launch(
    fake_launchable_dir: LaunchableGameDir, slow_server: _SlowProgram
) -> None:
    """Kill sptmod while it waits for the server to close, then launch.

    The stop runs in a process of its own and can tidy up nothing. Once the
    server has ended, the launch must not be told that it is still closing.
    """
    d = fake_launchable_dir
    _stop_and_be_killed(d.root, slow_server)
    slow_server.let_it_close()
    slow_server.process.wait(timeout=4)

    _assert_a_new_server_is_started(d)


def test_what_a_killed_stop_left_running_can_still_be_stopped(
    tmp_path: Path, slow_program: _SlowProgram, spawn_sleeper: SpawnSleeper
) -> None:
    """Kill sptmod while the game still ignores the request to close, then stop again.

    The server was not asked yet, so both programs still run. They have to be
    offered for closing as before, or nothing could ever close them.
    """
    server = spawn_sleeper()
    write_launch_state(
        tmp_path,
        profile_id="earlier",
        server=_ref(server, started_by_sptmod=True),
        client=_ref(slow_program.process),
    )

    _stop_and_be_killed(tmp_path, slow_program)

    assert (slow_program.process.poll(), server.poll()) == (None, None)
    assert launch_status(tmp_path) == LaunchStatus(
        True,
        True,
        server.pid,
        slow_program.process.pid,
        "earlier",
        server_stoppable=True,
        client_stoppable=True,
    )
    slow_program.forget_the_request()
    with ThreadPoolExecutor() as pool:
        stopping = pool.submit(stop_game, tmp_path)
        try:
            slow_program.wait_until_closing()
        finally:
            slow_program.let_it_close()
        stopped = stopping.result()
    assert (stopped.server_stopped, stopped.client_stopped) == (True, True)
    slow_program.process.wait(timeout=4)
    server.wait(timeout=4)


def test_a_second_stop_neither_fails_nor_lets_a_launch_in(
    fake_launchable_dir: LaunchableGameDir, slow_server: _SlowProgram
) -> None:
    """Stop twice, as an impatient player does, and launch before the first stop is done.

    The second stop may return at once or wait for the server as well, so it
    gets half a second before the launch. It must not give the launch way:
    the server still closes. Once it has, both stops end without an error.
    """
    d = fake_launchable_dir
    with ThreadPoolExecutor() as pool:
        first = pool.submit(stop_game, d.root)
        try:
            slow_server.wait_until_closing()
            second = pool.submit(stop_game, d.root)
            wait([second], timeout=0.5)

            with pytest.raises(LaunchError, match="being closed"):
                _launch_here(d)
            assert slow_server.process.poll() is None
        finally:
            slow_server.let_it_close()
        assert first.result().server_stopped is True
        assert second.exception() is None

    _assert_a_new_server_is_started(d)


def test_stopping_while_a_launch_looks_for_its_server_ends_the_launch(
    fake_launchable_dir: LaunchableGameDir, spawn_sleeper: SpawnSleeper
) -> None:
    """Stop at the first question of a launch that would play on sptmod's own server.

    The server answers that question and is closed by the stop, so the launch
    must not take the answer for the server of somebody else.
    """
    d = fake_launchable_dir
    server = spawn_sleeper()
    write_launch_state(d.root, stop_server_on_exit=False, server=_ref(server, started_by_sptmod=True))
    stopped: list[bool] = []

    def _ping(_request: httpx.Request) -> httpx.Response:
        stopped.append(stop_game(d.root).server_stopped)
        return httpx.Response(200, json={"Response": "Pong!"})

    with respx.mock(base_url=d.base_url, assert_all_called=False) as router:
        router.get(PING_PATH).mock(side_effect=_ping)
        login_ok(router)

        with pytest.raises(LaunchError):
            launch_profile(d.root, d.profile_id)

    assert stopped == [True]
    assert not running_in(d.root)
    assert launch_status(d.root) == LaunchStatus(
        False, False, 0, 0, "", server_stoppable=False, client_stoppable=False
    )


def test_a_stop_closes_everything_in_a_folder_that_cannot_be_written(
    tmp_path: Path, spawn_sleeper: SpawnSleeper
) -> None:
    """Stop the game of a folder that became read-only after the launch.

    Neither can launches be kept out nor the notes be removed there, but
    closing the programs needs no writing.
    """
    server, game = spawn_sleeper(), spawn_sleeper()
    write_launch_state(tmp_path, server=_ref(server, started_by_sptmod=True), client=_ref(game))
    tmp_path.chmod(0o555)
    try:
        result = stop_game(tmp_path)
    finally:
        tmp_path.chmod(0o755)

    assert (result.server_stopped, result.client_stopped) == (True, True)
    server.wait(timeout=4)
    game.wait(timeout=4)


def test_a_launch_refused_for_an_unknown_reason_claims_none(fake_launchable_dir: LaunchableGameDir) -> None:
    """Launch while the lock is held and its file does not say what for.

    On Windows a locked file cannot be read, and anywhere the file is empty
    for a moment after the lock was taken. The launch is refused without
    claiming to know whether the game is being started or closed. The lock is
    held through a second handle, which counts as another holder.
    """
    d = fake_launchable_dir
    with (d.root / LAUNCH_LOCK_FILE_NAME).open("w", encoding="utf-8") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)

        with pytest.raises(LaunchError) as refusal:
            _launch_here(d)

    assert str(refusal.value) == "The game is still being started or closed. Try again in a moment."
    assert not running_in(d.root)
