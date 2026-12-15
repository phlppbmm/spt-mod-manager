"""A git that can be stopped or made to fail at any step of an operation.

:class:`InterruptingGit` puts it first on the ``PATH`` of a scenario. A step
is a git call that can change the repository or the index, whatever its
subcommand; :mod:`blackbox.stub_git_program` lists the ones that cannot. The
steps are numbered, so a scenario counts them in an undisturbed run and then
interrupts every one of them without knowing how sptmod records a change. A
step that is never reached raises :class:`~blackbox.errors.HarnessError`, so
no scenario can come out as if something had been interrupted.
"""

import shutil
import subprocess
import sys
import time
from pathlib import Path

import blackbox
from blackbox import stub_git_program as program
from blackbox.errors import HarnessError
from blackbox.isolation import IsolatedEnvironment

_DEADLINE_SECONDS = 60.0
_POLL_SECONDS = 0.005


class InterruptingGit:
    """The substitute git of one environment.

    Args:
        directory: A new folder for the program and its orders.
        environment: The environment whose processes get to use it.
    """

    def __init__(self, directory: Path, environment: IsolatedEnvironment) -> None:
        """Put the substitute first on the ``PATH``; it passes everything on for now.

        Raises:
            HarnessError: there is no real git.
        """
        real = shutil.which("git")
        if real is None:
            raise HarnessError("there is no git on the PATH")
        self._directory = directory
        programs = directory / "bin"
        programs.mkdir(parents=True)
        script = programs / "git"
        sources = str(Path(blackbox.__file__).parents[1])
        script.write_text(
            f"#!{sys.executable} -IS\n"
            "import os, sys\n"
            f"if not os.path.exists({str(directory / program.ORDER)!r}):\n"
            f"    os.execv({real!r}, ['git', *sys.argv[1:]])\n"
            f"sys.path.insert(0, {sources!r})\n"
            "from blackbox.stub_git_program import run\n"
            f"run({str(directory)!r}, {real!r})\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
        environment.search_path.insert(0, programs)

    def count_steps(self) -> None:
        """Count the steps from now on; :meth:`steps` returns them."""
        self._order(program.COUNT, 0)

    def steps(self) -> list[str]:
        """Return the subcommand of every step so far, in order.

        Raises:
            HarnessError: there was none, so there is nothing to interrupt.
        """
        path = self._directory / program.STEPS
        found = path.read_text(encoding="utf-8").split() if path.exists() else []
        if not found:
            raise HarnessError("sptmod made no git call that changes anything")
        return found

    def hold_before(self, step: int) -> None:
        """Hold step number ``step``, the first one being 1, before git runs."""
        self._order(program.HOLD_BEFORE, step)

    def hold_after(self, step: int) -> None:
        """Hold step number ``step`` after git has finished it."""
        self._order(program.HOLD_AFTER, step)

    def refuse(self, step: int) -> None:
        """Let step number ``step`` fail without running it, as a full disk or a hook would."""
        self._order(program.REFUSE, step)

    def require_reached(self) -> None:
        """Make sure the ordered step has happened.

        Raises:
            HarnessError: it has not, or the real git failed at it.
        """
        path = self._directory / program.REACHED
        if not path.exists():
            raise HarnessError("the operation never got to the step it was to be interrupted at")
        outcome = path.read_text(encoding="utf-8")
        if outcome != "0":
            raise HarnessError(f"the real git failed with {outcome} at the step to be interrupted")

    def wait_until_held(self, process: subprocess.Popen[str]) -> None:
        """Wait until the operation of ``process`` is held at the ordered step.

        Raises:
            HarnessError: the operation ended without getting there, the real
                git failed at that step, or it took too long.
        """
        deadline = time.monotonic() + _DEADLINE_SECONDS
        while not (self._directory / program.REACHED).exists():
            if process.poll() is not None or time.monotonic() > deadline:
                break
            time.sleep(_POLL_SECONDS)
        self.require_reached()

    def release(self) -> None:
        """Let the held call, and with it the operation, continue."""
        (self._directory / program.RELEASED).touch()

    def _order(self, action: str, step: int) -> None:
        for leftover in (program.TAKEN, program.STEPS, program.REACHED, program.RELEASED):
            (self._directory / leftover).unlink(missing_ok=True)
        (self._directory / program.ORDER).write_text(f"{action} {step}", encoding="utf-8")
