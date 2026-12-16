"""Helpers shared by the launch test modules.

Holds the two respx routes every launch test sets up, the progress capture,
the poll-until helper, the fake clock the watcher tests drive, the look at
which programs still run and a real program that holds a port without being an
SPT server, so ``test_launch.py`` and its siblings each import them instead of
carrying their own copy.
"""

import shutil
import socket
import struct
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress
from pathlib import Path
from socketserver import BaseRequestHandler, TCPServer

import psutil
import respx

from sptmod.core.launch import LAUNCH_LOG_FILE_NAME
from sptmod.core.models import Progress
from sptmod.core.sptserver import LOGIN_PATH, PING_PATH


def capture_progress() -> tuple[list[tuple[str, int, str]], Progress]:
    """Capture all progress callback invocations into a list for inspection.

    Returns a tuple of (events, callback). The callback appends (step, percent,
    message) tuples; events is readable to verify the order and values of each
    reported step.
    """
    events: list[tuple[str, int, str]] = []

    def _capture(step: str, percent: int, message: str) -> None:
        events.append((step, percent, message))

    return events, _capture


def pong_route(router: respx.MockRouter) -> respx.Route:
    """Mock the SPT server to respond successfully to ping requests."""
    return router.get(PING_PATH).respond(200, json={"Response": "Pong!"})


def login_ok(router: respx.MockRouter) -> respx.Route:
    """Set up respx to return a successful login response.

    Routes PUT requests to LOGIN_PATH to reply with HTTP 200 and
    {"Response": true}, simulating a profile that the server accepts.
    """
    return router.put(LOGIN_PATH).respond(200, json={"Response": True})


def sleep_program() -> str:
    """Return a sleep program that also runs as a copy under another name.

    Ubuntu 26.04 combines its core utilities in one program, which refuses to
    run under a name it does not know; GNU sleep is called ``gnusleep`` there.
    """
    found = shutil.which("gnusleep") or shutil.which("sleep")
    assert found is not None
    return found


def wait_until(predicate: Callable[[], bool], timeout: float = 4.0) -> None:
    """Repeatedly call predicate until it returns true or timeout expires.

    Sleeps 20ms between polls; raises AssertionError if the deadline passes
    before predicate becomes true. Timeout defaults to 4 seconds.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition was never met")


def while_the_game_starts(root: Path, action: Callable[[], None]) -> Progress:
    """Return a progress callback that has ``action`` run while a launch starts its game.

    The launch log names the game just before it is started, and the launch
    then waits half a second for it to fail; ``action`` runs in that time, in
    a thread of its own.
    """
    log_file = root / LAUNCH_LOG_FILE_NAME

    def _act() -> None:
        wait_until(lambda: "Starting the game: " in log_file.read_text(encoding="utf-8"))
        action()

    def _progress(step: str, percent: int, message: str) -> None:
        del percent, message
        if step == "client":
            threading.Thread(target=_act).start()

    return _progress


def ticking(on_tick: Callable[[int], None]) -> tuple[Callable[[float], None], Callable[[], float]]:
    """Return a sleep/clock pair that moves a fake clock instead of waiting.

    Injected into ``watch_game`` so a test that watches a game never waits on a
    real clock. ``on_tick`` receives the number of the sleep that just
    happened, which is where a test reads the state file and where it starts or
    ends its throwaway processes.
    """
    now = 0.0
    tick = 0

    def _sleep(seconds: float) -> None:
        nonlocal now, tick
        tick += 1
        now += seconds
        on_tick(tick)

    def _clock() -> float:
        return now

    return _sleep, _clock


def no_tick(_tick: int) -> None:
    """Ignore the tick count: for a watch that starts and ends no process."""
    return None


def alive(pid: int) -> bool:
    """Return whether ``pid`` runs; one that ended and awaits reaping does not."""
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def running_in(root: Path) -> list[str]:
    """Return the command line of every process this test started in ``root``."""
    found: list[str] = []
    for child in psutil.Process().children(recursive=True):
        with suppress(psutil.Error):
            if alive(child.pid) and Path(child.cwd()).is_relative_to(root):
                found.append(" ".join(child.cmdline()))
    return found


def reset(connection: socket.socket) -> None:
    """Abort the connection, which the other side sees as a reset."""
    connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    connection.close()


@contextmanager
def program_on_a_port(answer: Callable[[socket.socket], None]) -> Generator[str]:
    """Run a program that meets every TLS greeting with ``answer``; yield its base URL."""

    class Handler(BaseRequestHandler):
        """Reads the greeting of one connection and answers it."""

        def handle(self) -> None:
            """Read what the client sent first, then answer."""
            self.request.recv(65536)
            answer(self.request)

    with TCPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield f"https://127.0.0.1:{server.server_address[1]}"
        finally:
            server.shutdown()
            thread.join()
