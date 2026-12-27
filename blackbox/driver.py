"""Calls the sptmod binary and checks the state of one game folder.

:class:`Sptmod` is bound to a binary, an environment and a game folder. Its
``cli`` and ``rpc`` run a call to the end, ``start_cli`` and ``start_rpc``
return a :class:`RunningCall` to wait for, watch or kill, and
``arrange_cli`` and ``arrange_rpc`` are for steps that only prepare a
scenario: they raise :class:`~blackbox.errors.HarnessError` when they fail.
"""

import contextlib
import json
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import IO, NamedTuple

import psutil

from blackbox.errors import HarnessError
from blackbox.game import GameFolder
from blackbox.isolation import IsolatedEnvironment
from blackbox.json_values import Json, as_list, as_object, as_text
from blackbox.snapshot import Tree, describe_differences

BINARY_ENV = "SPTMOD_BINARY"
CALL_TIMEOUT = 90.0
_POLL_SECONDS = 0.01


@dataclass(frozen=True)
class SptmodBinary:
    """The program under test; ``packaged`` tells a PyInstaller build from a source one."""

    path: Path
    packaged: bool


class ModLine(NamedTuple):
    """One row of the mod list."""

    name: str
    version: str
    state: str


@dataclass(frozen=True)
class ProgressEvent:
    """One progress report of an RPC call."""

    step: str
    percent: int
    message: str


@dataclass(frozen=True)
class CliResult:
    """Outcome of a command line call."""

    call: str
    exit_code: int
    output: str
    errors: str

    def describe(self) -> str:
        """Return everything the call said, for an assertion message."""
        return f"{self.call} ended with {self.exit_code}\n{self.output}{self.errors}"


@dataclass(frozen=True)
class RpcError:
    """The error envelope of an RPC call."""

    code: str
    message: str
    details: dict[str, Json]


@dataclass(frozen=True)
class RpcResult:
    """Outcome of an RPC call: its progress events and its one closing envelope.

    ``closing`` is the parsed last line; ``diagnostics`` is what went to stderr.
    """

    call: str
    exit_code: int
    progress: list[ProgressEvent]
    closing: dict[str, Json]
    diagnostics: str

    @property
    def succeeded(self) -> bool:
        """Whether the call answered with a result and exit code 0."""
        return self.closing.get("event") == "result" and self.exit_code == 0

    @property
    def data(self) -> Json:
        """The result; asserts that the call succeeded."""
        assert self.succeeded, self.describe()
        return self.closing["data"]

    @property
    def error(self) -> RpcError:
        """The error; asserts that the call failed with an error envelope."""
        assert self.closing.get("event") == "error" and self.exit_code != 0, self.describe()
        body = as_object(self.closing["data"])
        return RpcError(as_text(body["code"]), as_text(body["error"]), as_object(body.get("details") or {}))

    def describe(self) -> str:
        """Return the envelope and the diagnostics, for an assertion message."""
        return f"{self.call} ended with {self.exit_code}: {json.dumps(self.closing)}\n{self.diagnostics}"


class RunningCall[T]:
    """A started call of the binary.

    Attributes:
        process: The child process.
    """

    def __init__(
        self,
        command: Sequence[str],
        directory: Path,
        variables: Mapping[str, str],
        stdin: str,
        finish: Callable[[str, int, list[str], str], T],
    ) -> None:
        """Start ``command`` in ``directory``; ``finish`` turns its output into the result."""
        self.process = _open(command, directory, variables)
        self._call = f"sptmod {' '.join(command[1:])}"
        self._finish = finish
        self._lines: list[str] = []
        self._errors: list[str] = []
        self._readers = [_collect(self.process.stdout, self._lines), _collect(self.process.stderr, self._errors)]
        if self.process.stdin is None:
            raise HarnessError("the child process has no stdin")
        with contextlib.suppress(BrokenPipeError), self.process.stdin as sink:
            sink.write(stdin)

    def wait(self, timeout: float = CALL_TIMEOUT) -> T:
        """Wait for the call to end and return its result.

        Raises:
            HarnessError: it did not end in time, and is killed then, or a
                process it left running still holds its output open.
        """
        try:
            exit_code = self.process.wait(timeout)
        except subprocess.TimeoutExpired as error:
            self.kill()
            output = "".join([*self._lines, *self._errors])
            raise HarnessError(f"{self._call} did not end within {timeout} s\n{output}") from error
        for reader in self._readers:
            reader.join(timeout)
            if reader.is_alive():
                raise HarnessError(f"{self._call} ended, but a process it started keeps its output open")
        return self._finish(self._call, exit_code, list(self._lines), "".join(self._errors))

    def wait_for_output(self, text: str, timeout: float = CALL_TIMEOUT) -> None:
        """Wait until a line of the output contains ``text``, such as a progress step.

        Raises:
            HarnessError: the call ended or the time ran out without it.
        """
        deadline = time.monotonic() + timeout
        while True:
            # Asked before looking, so the last line of a call that ends now is seen.
            over = time.monotonic() > deadline or not any(reader.is_alive() for reader in self._readers)
            if any(text in line for line in list(self._lines)):
                return
            if over:
                raise HarnessError(f"{self._call} never reported {text!r}: {self._lines}{self._errors}")
            time.sleep(_POLL_SECONDS)

    def kill(self) -> None:
        """Kill the process at once, with every process it has started, and wait for them.

        Returning only once they are gone keeps a surviving ``git`` from
        changing files while the scenario already looks at them. The process
        stands still first, or it could start another one after they are listed.
        """
        with contextlib.suppress(psutil.NoSuchProcess):
            psutil.Process(self.process.pid).suspend()
            children = psutil.Process(self.process.pid).children(recursive=True)
            self.process.kill()
            for child in children:
                with contextlib.suppress(psutil.NoSuchProcess):
                    child.kill()
            psutil.wait_procs(children, CALL_TIMEOUT)
        self.process.wait(CALL_TIMEOUT)


class Sptmod:
    """The binary working on one game folder.

    Args:
        binary: The program under test.
        environment: The isolated environment its processes run in.
        game: The game folder commands run in and RPC calls are about.
    """

    def __init__(self, binary: SptmodBinary, environment: IsolatedEnvironment, game: GameFolder) -> None:
        """Bind the three together; nothing runs yet."""
        self.binary = binary
        self.environment = environment
        self.game = game

    def start_cli(self, *arguments: str, answers: str = "") -> RunningCall[CliResult]:
        """Start ``sptmod ARGUMENTS`` in the game folder, with ``answers`` on its stdin."""
        return self._start(arguments, answers, self.game.root, _cli_result)

    def cli(self, *arguments: str, answers: str = "") -> CliResult:
        """Run ``sptmod ARGUMENTS`` to the end."""
        return self.start_cli(*arguments, answers=answers).wait()

    def start_rpc(self, function: str, **request: Json) -> RunningCall[RpcResult]:
        """Start ``sptmod rpc FUNCTION`` from outside the game folder.

        ``path`` is the game folder unless the request names another one;
        ``path=None`` leaves it out for the functions that take none.
        """
        fields: dict[str, Json] = {"path": str(self.game.root), **request}
        if fields["path"] is None:
            del fields["path"]
        return self._start(("rpc", function), json.dumps(fields), self.environment.home, _rpc_result)

    def rpc(self, function: str, **request: Json) -> RpcResult:
        """Run ``sptmod rpc FUNCTION`` to the end; see :meth:`start_rpc`."""
        return self.start_rpc(function, **request).wait()

    def arrange_cli(self, *arguments: str, answers: str = "") -> CliResult:
        """Run a command the scenario needs to succeed.

        Raises:
            HarnessError: it ended with an error.
        """
        result = self.cli(*arguments, answers=answers)
        if result.exit_code != 0:
            raise HarnessError(result.describe())
        return result

    def arrange_rpc(self, function: str, **request: Json) -> Json:
        """Run an RPC call the scenario needs to succeed and return its result.

        Raises:
            HarnessError: it ended with an error.
        """
        result = self.rpc(function, **request)
        if not result.succeeded:
            raise HarnessError(result.describe())
        return result.data

    def mod_details(self) -> list[dict[str, Json]]:
        """Return the full entries of ``list_mods``, disabled and removed mods included."""
        return [as_object(entry) for entry in as_list(self.arrange_rpc("list_mods", include_all=True))]

    def mods(self) -> list[ModLine]:
        """Return the mod list, disabled and removed mods included, sorted by name."""
        return sorted(_mod_line(entry) for entry in self.mod_details())

    def pending(self) -> dict[str, Json]:
        """Return what ``status`` reports as changed or foreign, empty groups left out."""
        report = as_object(self.arrange_rpc("status"))
        return {group: entries for group, entries in report.items() if entries and group != "spt_version"}

    def check(
        self,
        files: Tree,
        mods: Iterable[tuple[str, str, str]],
        pending: Mapping[str, Json] | None = None,
        *,
        exact_modes: bool = False,
    ) -> None:
        """Assert the complete state: every file, the mod list and the pending changes.

        All three are compared before anything fails, so one message tells the
        whole story. A list or a status that cannot be read at all raises
        :class:`~blackbox.errors.HarnessError`, which no known-bug marker hides.

        Args:
            files: The expected files of the game folder.
            mods: The expected mod list as ``(name, version, state)``, in any
                order, disabled and removed mods included.
            pending: What ``status`` has to report; nothing by default.
            exact_modes: Compare all permission bits, not just the executable one.
        """
        expected_mods = sorted(ModLine(*line) for line in mods)
        with ThreadPoolExecutor(max_workers=2) as pool:
            listing, report = pool.submit(self.mods), pool.submit(self.pending)
            actual_mods, actual_pending = listing.result(), report.result()
        problems: list[str] = []
        differences = files.differences(self.game.tree(), exact_modes=exact_modes)
        if differences:
            problems.append(f"the game folder differs:\n{describe_differences(differences)}")
        if actual_mods != expected_mods:
            problems.append(f"the mod list differs:\n  expected {expected_mods}\n  is       {actual_mods}")
        if actual_pending != dict(pending or {}):
            problems.append(f"pending changes differ:\n  expected {pending or {}}\n  is       {actual_pending}")
        assert not problems, "\n".join(problems)

    def _start[T](
        self,
        arguments: Sequence[str],
        stdin: str,
        directory: Path,
        finish: Callable[[str, int, list[str], str], T],
    ) -> RunningCall[T]:
        return RunningCall(
            [str(self.binary.path), *arguments], directory, self.environment.variables(), stdin, finish
        )


def find_binary(named: str | None) -> SptmodBinary:
    """Return the binary under test: ``named``, else ``$SPTMOD_BINARY``, else the one on ``PATH``.

    Raises:
        HarnessError: there is none, or it does not run.
    """
    wanted = named or os.environ.get(BINARY_ENV) or "sptmod"
    found = shutil.which(wanted)
    if found is None:
        raise HarnessError(f"no sptmod binary at {wanted!r}; name one with --sptmod-binary or {BINARY_ENV}")
    path = Path(found).resolve()
    try:
        probe = subprocess.run([path, "version"], capture_output=True, text=True, timeout=CALL_TIMEOUT, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise HarnessError(f"{path} cannot be run: {error}") from error
    if probe.returncode != 0 or not probe.stdout.startswith("sptmod "):
        raise HarnessError(f"{path} is no working sptmod: {probe.stdout}{probe.stderr}")
    return SptmodBinary(path, packaged=(path.parent / "_internal").is_dir())


def _open(command: Sequence[str], directory: Path, variables: Mapping[str, str]) -> subprocess.Popen[str]:
    """Start ``command`` with pipes on all three streams; the caller owns the process."""
    return subprocess.Popen(
        command,
        cwd=directory,
        env=variables,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )


def _collect(stream: IO[str] | None, lines: list[str]) -> threading.Thread:
    """Append every line of ``stream`` to ``lines`` in the background."""
    if stream is None:
        raise HarnessError("the child process has no output")

    def read() -> None:
        with stream:
            for line in stream:
                lines.append(line)

    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    return thread


def _cli_result(call: str, exit_code: int, lines: list[str], errors: str) -> CliResult:
    return CliResult(call, exit_code, "".join(lines), errors)


def _rpc_result(call: str, exit_code: int, lines: list[str], errors: str) -> RpcResult:
    """Parse the output of an RPC call: progress events, then one closing envelope.

    Raises:
        HarnessError: the output breaks that protocol.
    """
    try:
        documents = [as_object(json.loads(line)) for line in lines]
    except ValueError as error:
        raise HarnessError(f"{call} wrote something else than JSON lines: {lines}\n{errors}") from error
    events = [document.get("event") for document in documents]
    if events[-1:] not in (["result"], ["error"]) or set(events[:-1]) - {"progress"}:
        raise HarnessError(f"{call} (exit code {exit_code}) broke the protocol: {lines}\n{errors}")
    progress = [_progress_event(document) for document in documents[:-1]]
    return RpcResult(call, exit_code, progress, documents[-1], errors)


def _progress_event(document: dict[str, Json]) -> ProgressEvent:
    percent = document["percent"]
    if not isinstance(percent, int):
        raise HarnessError(f"a progress event without a percentage: {document}")
    return ProgressEvent(as_text(document["step"]), percent, as_text(document["message"]))


def _mod_line(entry: Mapping[str, Json]) -> ModLine:
    return ModLine(as_text(entry["name"]), as_text(entry["version"]), as_text(entry["state"]))
