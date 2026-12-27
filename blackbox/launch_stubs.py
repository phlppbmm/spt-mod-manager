"""The stand-ins for the SPT server and the game, and the processes they become.

:class:`LaunchStubs` prepares a game folder so that launching it starts the
programs of :mod:`blackbox.stub_programs`, and tells which of them run.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import psutil

import blackbox
from blackbox import stub_programs
from blackbox.errors import HarnessError
from blackbox.game import GameFolder
from blackbox.isolation import IsolatedEnvironment
from blackbox.scenario_processes import ScenarioProcesses

_DEADLINE_SECONDS = 60.0
_POLL_SECONDS = 0.02


@dataclass(frozen=True)
class StubProcess:
    """One started stub and what it saw.

    Attributes:
        role: ``server``, ``umu`` or ``game``.
        pid: Its process number.
        arguments: Its command line, the program first.
        folder: The folder it was started in.
        environment: The variables it was started with.
    """

    role: str
    pid: int
    arguments: list[str]
    folder: Path
    environment: dict[str, str]


class ReservedPort:
    """A free port of 127.0.0.1 nobody else is given while it is reserved.

    The reserving socket does not listen, so a connection is refused until a
    stub, which shares the port, starts to.
    """

    def __init__(self) -> None:
        """Reserve a port the system picks."""
        self._socket = socket.socket()
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        self._socket.bind(("127.0.0.1", 0))
        self.number: int = self._socket.getsockname()[1]

    def release(self) -> None:
        """Give the port up, for a program that does not share it."""
        self._socket.close()


class LaunchStubs:
    """The stubs of one scenario.

    Args:
        directory: A new folder for the programs and what they note down.
        environment: The environment of the scenario.
        certificate: A file with the key and the certificate of the server.

    Attributes:
        umu: The program the launcher settings name to run the game with.
        port: The port the server of the prepared game listens on.
    """

    def __init__(self, directory: Path, environment: IsolatedEnvironment, certificate: Path) -> None:
        """Write the programs; nothing runs yet."""
        directory.mkdir()
        shutil.copy(certificate, directory / stub_programs.CERTIFICATE)
        self.umu = directory / "umu-run"
        self.port = ReservedPort()
        self._directory = directory
        self._environment = environment
        self._processes = ScenarioProcesses(environment)
        self._started_here: list[subprocess.Popen[bytes]] = []
        self._write_program(self.umu, "run_umu")
        self._write_program(directory / "EscapeFromTarkov.exe", "run_game")
        self.behave()

    def behave(
        self, *, server: str = "answers", client: str = "plays", visible: bool = False, runner: int | None = None
    ) -> None:
        """Choose how the programs started from now on behave.

        Args:
            server: ``answers``, ``waits`` until :meth:`let_server_answer`,
                ``exits`` at once, ``refuses-logins``, ``closes-slowly`` and
                answers until :meth:`let_server_close`, or ``is-no-spt`` and
                knows no page a launcher asks for.
            client: ``plays``, ``exits`` with an error at once, or
                ``prepares-files`` until :meth:`let_game_finish_its_files`.
            visible: Whether server and game carry the process names of SPT.
            runner: The process the programs end with; by default this test run.
        """
        names = "visible" if visible else "hidden"
        behaviour = {"server": server, "client": client, "names": names, "runner": str(runner or os.getpid())}
        (self._directory / stub_programs.BEHAVIOUR).write_text(json.dumps(behaviour), encoding="utf-8")

    def let_server_answer(self) -> None:
        """Let a server that ``waits`` accept connections."""
        (self._directory / stub_programs.SERVER_GATE).touch()

    def let_game_finish_its_files(self) -> None:
        """Let a game that ``prepares-files`` write the last one."""
        (self._directory / stub_programs.GAME_GATE).touch()

    def wait_for_closing_server(self) -> None:
        """Wait until a server that ``closes-slowly`` was asked to close."""
        self.wait_until((self._directory / stub_programs.SERVER_CLOSING).exists, "the server is asked to close")

    def let_server_close(self) -> None:
        """Let a server that ``closes-slowly`` end."""
        (self._directory / stub_programs.SERVER_CLOSE_GATE).touch()

    def prepare(self, game: GameFolder, port: int | None = None) -> None:
        """Make ``game`` launchable: its server, its address and the launcher settings.

        Server and address are program files sptmod keeps track of, so this
        belongs before the setup.
        """
        runtime = game.layout.runtime
        self._write_program(game.path(f"{runtime}/SPT.Server.Linux"), "run_server")
        address = {"ip": "127.0.0.1", "port": self.port.number if port is None else port}
        game.write({f"{runtime}/SPT_Data/configs/http.json": json.dumps(address).encode()})
        self.write_launcher_settings(game, {"UmuPath": str(self.umu)})

    def write_launcher_settings(self, game: GameFolder, linux: dict[str, object]) -> None:
        """Write the settings of the official launcher with the ``linux`` section given."""
        document = {"Server": {"Url": "https://127.0.0.1:6969"}, "LinuxSettings": linux}
        game.write({f"{game.layout.runtime}/user/Launcher/LauncherSettings.json": json.dumps(document).encode()})

    def record_git(self) -> None:
        """Let sptmod find a git that notes its environment as role ``git``."""
        folder = self._directory / "bin"
        folder.mkdir()
        self._write_program(folder / "git", "run_git")
        self._environment.search_path.insert(0, folder)

    def start_server(self, game: GameFolder) -> StubProcess:
        """Start the server of ``game`` without sptmod and wait until it answers."""
        process = _start_in(game.path(game.layout.runtime), "SPT.Server.Linux", self._environment.variables())
        self._started_here.append(process)
        ready = stub_programs.answering_path(self._directory, process.pid)
        self.wait_until(ready.exists, "the server started by the test answers")
        return next(stub for stub in self.started("server") if stub.pid == process.pid)

    def started(self, role: str) -> list[StubProcess]:
        """Return every stub of ``role`` started so far, also the ended ones."""
        notes = [(path, json.loads(path.read_text())) for path in self._directory.glob("started-*.json")]
        return [
            StubProcess(
                role,
                int(path.stem.removeprefix("started-")),
                note["arguments"],
                Path(note["folder"]),
                note["environment"],
            )
            for path, note in notes
            if note["role"] == role
        ]

    def offer_bundle(self, name: str, content: bytes) -> None:
        """Let every server offer the mod file ``name`` to the players that join it."""
        file = stub_programs.bundles_folder(self._directory) / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)

    def seen_by(self, game: StubProcess) -> dict[str, bytes]:
        """Return the game files SPT 5 patches, as ``game`` found them when it started."""
        path = stub_programs.seen_path(self._directory, game.pid)
        note: dict[str, str] = json.loads(path.read_text(encoding="utf-8"))
        return {name: content.encode() for name, content in note.items()}

    def running(self, role: str) -> list[StubProcess]:
        """Return the stubs of ``role`` that run right now."""
        alive = {process.pid for process in self._processes.running()}
        return [stub for stub in self.started(role) if stub.pid in alive]

    def wait_for(self, role: str) -> StubProcess:
        """Wait until exactly one stub of ``role`` runs and return it."""
        self.wait_until(lambda: len(self.running(role)) == 1, f"one {role} runs")
        return self.running(role)[0]

    def logins(self) -> list[str]:
        """Return the accounts that signed in at the server, in order."""
        path = stub_programs.logins_path(self._directory)
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def end(self, stub: StubProcess) -> None:
        """Let ``stub`` end the way a program is closed, and wait until it is gone."""
        for process in self._processes.running():
            if process.pid == stub.pid:
                process.terminate()
        self.wait_until(lambda: stub not in self.running(stub.role), f"the {stub.role} has ended")

    def helpers_run(self) -> bool:
        """Return whether sptmod has a process of its own running in the background."""
        return bool(self._helpers())

    def wait_for_helpers(self) -> None:
        """Wait until no process of the scenario is left except the stubs.

        That is the moment the process watching the game has done its work,
        or has died without doing any.
        """
        self.wait_until(lambda: not self.helpers_run(), "sptmod has finished its work in the background")

    def wait_until(self, condition: Callable[[], bool], expectation: str) -> None:
        """Poll until ``condition`` holds.

        Raises:
            HarnessError: it did not within a generous time.
        """
        deadline = time.monotonic() + _DEADLINE_SECONDS
        while not condition():
            if time.monotonic() > deadline:
                raise HarnessError(f"waited in vain until {expectation}")
            time.sleep(_POLL_SECONDS)

    def close(self) -> None:
        """End every process of the scenario and give up the port."""
        self._processes.kill_all()
        for started in self._started_here:
            started.wait()
        self.port.release()

    def _helpers(self) -> list[psutil.Process]:
        stubs = {int(path.stem.removeprefix("started-")) for path in self._directory.glob("started-*.json")}
        return [process for process in self._processes.running() if process.pid not in stubs]

    def _write_program(self, path: Path, entry: str) -> None:
        """Write the executable ``path`` running ``entry`` of the stub programs."""
        sources = str(Path(blackbox.__file__).parents[1])
        path.write_text(
            f"#!{sys.executable} -IS\n"
            "import sys\n"
            "from pathlib import Path\n"
            f"sys.path.insert(0, {sources!r})\n"
            f"from blackbox.stub_programs import {entry}\n"
            f"{entry}(Path({str(self._directory)!r}))\n",
            encoding="utf-8",
        )
        path.chmod(0o755)


def _start_in(folder: Path, program: str, variables: dict[str, str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen([folder / program], cwd=folder, env=variables)


def create_certificate(directory: Path) -> Path:
    """Create a self-signed certificate with its key and return the file holding both.

    Raises:
        HarnessError: the openssl command line tool is missing or failed.
    """
    key, certificate = directory / "key.pem", directory / "only-certificate.pem"
    command = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-noenc", "-days", "2", "-subj", "/CN=127.0.0.1"]
    try:
        done = subprocess.run(
            [*command, "-keyout", key, "-out", certificate], capture_output=True, text=True, check=False
        )
    except OSError as error:
        raise HarnessError(f"openssl cannot be run: {error}") from error
    if done.returncode != 0:
        raise HarnessError(f"openssl created no certificate: {done.stderr}")
    both = directory / stub_programs.CERTIFICATE
    both.write_bytes(key.read_bytes() + certificate.read_bytes())
    return both
