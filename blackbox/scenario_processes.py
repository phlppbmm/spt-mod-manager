"""Finding and ending every process one scenario has caused.

Each process of the scenario carries a secret of that scenario in its
environment. That secret, not a name or a process number, proves that a
process may be signalled. It also covers what sptmod starts on its own, such
as the process that waits for the game to close, however detached it is.
"""

import contextlib
import secrets
import time

import psutil

from blackbox.errors import HarnessError
from blackbox.isolation import IsolatedEnvironment

_SECRET_VARIABLE = "BLACKBOX_SCENARIO"
_DEADLINE_SECONDS = 60.0


class ScenarioProcesses:
    """The processes started in ``environment`` from now on, directly or indirectly."""

    def __init__(self, environment: IsolatedEnvironment) -> None:
        """Add the secret to ``environment``."""
        self._secret = secrets.token_hex(16)
        environment.extra[_SECRET_VARIABLE] = self._secret

    def running(self) -> list[psutil.Process]:
        """Return the processes of the scenario that run right now."""
        found: list[psutil.Process] = []
        for process in psutil.process_iter():
            with contextlib.suppress(psutil.Error, OSError):
                if process.environ().get(_SECRET_VARIABLE) == self._secret:
                    found.append(process)
        return found

    def kill_all(self) -> None:
        """Kill every process of the scenario and wait until all are gone.

        Raises:
            HarnessError: one of them survived.
        """
        deadline = time.monotonic() + _DEADLINE_SECONDS
        while remaining := self.running():
            if time.monotonic() > deadline:
                raise HarnessError(f"processes of the scenario survived: {remaining}")
            for process in remaining:
                with contextlib.suppress(psutil.NoSuchProcess):
                    process.kill()
            psutil.wait_procs(remaining, timeout=1)
