"""Launching, watching and stopping one game folder that runs on stubs."""

from collections.abc import Callable
from dataclasses import dataclass

import psutil

from blackbox.driver import RpcResult, RunningCall, Sptmod
from blackbox.game import DEFAULT_PROFILE_ID
from blackbox.json_values import Json, as_object
from blackbox.launch_stubs import LaunchStubs

ROLES = ("server", "umu", "game")
_SPT_NAMES = ("spt.server", "escapefromtark")
_ATTEMPTS = 5


@dataclass(frozen=True)
class LaunchScenario:
    """A managed game folder together with the stubs it starts."""

    sptmod: Sptmod
    stubs: LaunchStubs

    @classmethod
    def set_up(cls, sptmod: Sptmod, stubs: LaunchStubs) -> "LaunchScenario":
        """Make the unmanaged game of ``sptmod`` launchable and set it up."""
        stubs.prepare(sptmod.game)
        sptmod.arrange_rpc("init_game_dir")
        return cls(sptmod, stubs)

    def start_launch(self, **request: Json) -> RunningCall[RpcResult]:
        """Start launching the game's one profile unless ``request`` names another."""
        return self.sptmod.start_rpc("launch_profile", **{"profile_id": DEFAULT_PROFILE_ID, **request})

    def launch(self, **request: Json) -> RpcResult:
        """Launch and wait for the outcome; see :meth:`start_launch`."""
        return self.start_launch(**request).wait()

    def arrange_launch(self, **request: Json) -> None:
        """Launch where the scenario needs it to succeed, and wait until the game runs."""
        self.sptmod.arrange_rpc("launch_profile", profile_id=DEFAULT_PROFILE_ID, **request)
        self.stubs.wait_for("game")

    def close_game(self) -> None:
        """Close the game itself, not through sptmod, and wait until sptmod has reacted.

        The process watching the game first has to see it: one that starts to
        look after the game is gone waits two minutes for it to appear. The
        launch log in the game folder says when that is; where nothing
        watches there is nothing to wait for.
        """
        log = self.sptmod.game.path(".sptmod-launch.log")

        def noticed() -> bool:
            return not self.stubs.helpers_run() or "game is running" in log.read_text(encoding="utf-8")

        self.stubs.wait_until(noticed, "sptmod has noticed the running game")
        self.stubs.end(self.stubs.wait_for("game"))
        self.stubs.wait_until(lambda: not self.stubs.running("umu"), "umu has ended after its game")
        self.stubs.wait_for_helpers()

    def status(self) -> dict[str, Json]:
        """Return what ``launch_status`` reports."""
        return as_object(self.sptmod.rpc("launch_status").data)

    def stop(self) -> dict[str, Json]:
        """Stop the game and return the report; asserts that the call succeeded."""
        return as_object(self.sptmod.rpc("stop_game").data)

    def running_roles(self) -> list[str]:
        """Return the role of every stub that runs right now, one entry per process."""
        return [role for role in ROLES for _ in self.stubs.running(role)]

    def undisturbed(self, call: Callable[[], RpcResult]) -> RpcResult:
        """Return the outcome of ``call`` as if no other SPT ran on this machine.

        With the process scan on, sptmod rightly refuses to work next to any
        SPT process, also one of the player or of another test run. A refusal
        while this scenario runs none is therefore tried again once the others
        are gone. One that happens without any of them is the result.

        Raises:
            HarnessError: a foreign SPT process keeps running, so the scenario
                cannot tell anything.
        """
        result = call()
        for _ in range(_ATTEMPTS):
            if result.succeeded or result.error.code != "GAME_RUNNING" or self.running_roles():
                break
            self.stubs.wait_until(lambda: not _spt_processes(), "no foreign SPT process runs on this machine")
            result = call()
        return result


def _spt_processes() -> list[str]:
    """Return the names of the running processes on this machine that look like SPT.

    An ended one keeps its name until its parent has collected it, but does
    not run any more; sptmod does not count those either.
    """
    found: list[str] = []
    for process in psutil.process_iter(["name", "cmdline", "status"]):
        if process.info["status"] == psutil.STATUS_ZOMBIE:
            continue
        program = (process.info["cmdline"] or [""])[0].replace("\\", "/").rpartition("/")[2]
        if any(name in f"{process.info['name']} {program}".lower() for name in _SPT_NAMES):
            found.append(process.info["name"])
    return found
