"""Setting up a game folder, killed or failing halfway.

Before the setup there is nothing to go back to, so the contract is simpler
than for other operations: no file of the player changes, and setting up
again leads to a complete setup. That is an acceptance criterion of bead
``xje``; ``0o3`` covers the operations on a managed game.
"""

import shutil
from itertools import count
from pathlib import Path

import pytest

from blackbox.archives import server_mod
from blackbox.conftest import Connect
from blackbox.driver import RpcResult, RunningCall, Sptmod, SptmodBinary
from blackbox.errors import HarnessError
from blackbox.forge import FakeForge
from blackbox.game import build_game
from blackbox.interrupted_scenario import write_protected
from blackbox.interruption_sweep import Sweep
from blackbox.isolation import IsolatedEnvironment
from blackbox.layouts import SPT_41, SPT_50, Layout
from blackbox.scenario_processes import ScenarioProcesses
from blackbox.stub_git import InterruptingGit

_INSTALLED = server_mod("Realism", "2.1.0")


@pytest.fixture(name="sptmod")
def unmanaged_game(tmp_path: Path, connect: Connect) -> Sptmod:
    """Return the binary bound to an SPT 4.1 game sptmod has not seen yet."""
    return connect(build_game(tmp_path / "game", SPT_41))


class SetupTrial:
    """The setup of a fresh modded game, as a sweep interrupts it."""

    def __init__(self, directory: Path, binary: SptmodBinary, forge: FakeForge, layout: Layout) -> None:
        """Build a game with one mod installed by hand below ``directory``."""
        environment = IsolatedEnvironment(directory, forge)
        self.processes = ScenarioProcesses(environment)
        self.git = InterruptingGit(directory / "git", environment)
        self._directory = directory
        self._sptmod = Sptmod(binary, environment, build_game(directory / "game", layout))
        self._sptmod.game.place(_INSTALLED)
        self._before = self._sptmod.game.tree()

    def start(self) -> RunningCall[RpcResult]:
        """Start setting up with adoption."""
        return self._sptmod.start_rpc("init_game_dir", adopt=True)

    def require_complete(self, result: RpcResult) -> None:
        """Make sure the undisturbed setup succeeded.

        Raises:
            HarnessError: it did not.
        """
        if not result.succeeded:
            raise HarnessError(result.describe())

    def assert_recovered(self, result: RpcResult | None) -> None:
        """Assert that no file has changed and setting up again leads to a managed mod.

        A setup that had already done everything may be refused as done.
        """
        assert not self._before.differences(self._sptmod.game.tree(), exact_modes=True)
        again = self.start().wait()
        done = again.succeeded or again.error.code == "ALREADY_INITIALIZED"
        assert done, f"setting up again fails: {again.describe()}"
        self._sptmod.check(self._before, [("Realism", "2.1.0", "installed")], exact_modes=True)
        assert result is None or not result.succeeded or not again.succeeded, "success was reported for nothing"

    def close(self) -> None:
        """End what still runs and delete the game."""
        self.processes.kill_all()
        shutil.rmtree(self._directory, ignore_errors=True)


@pytest.fixture(params=[pytest.param(SPT_41, id="spt-4.1"), pytest.param(SPT_50, id="spt-5.0")])
def setup_sweep(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    sptmod_binary: SptmodBinary,
    forge: FakeForge,
    known_steps: dict[str, list[str]],
) -> Sweep:
    """Return the sweep over the setup."""
    layout: Layout = request.param
    numbers = count()
    return Sweep(
        lambda: SetupTrial(tmp_path / f"trial-{next(numbers)}", sptmod_binary, forge, layout),
        known_steps,
        f"setup-{layout.spt_version}",
    )


def test_killed_before_any_step_of_the_setup(setup_sweep: Sweep) -> None:
    """Kill the setup of a modded game before each step, then set up again.

    Afterwards the game is managed, the mod that was to be adopted is, no file
    has changed and nothing is pending. Steps are the ones of
    :mod:`blackbox.test_interrupted_steps`.
    """
    setup_sweep.kill_before_every_step()


def test_killed_after_the_last_step_of_the_setup(setup_sweep: Sweep) -> None:
    """Kill the setup when git has finished its last step; the same has to hold."""
    setup_sweep.kill_after_the_last_step()


def test_git_refuses_any_step_of_the_setup(setup_sweep: Sweep) -> None:
    """Let each step of the setup fail in turn, then set up again; the same has to hold."""
    setup_sweep.refuse_every_step()


def test_a_setup_in_a_protected_folder_can_be_repeated(sptmod: Sptmod) -> None:
    """Set up a game folder nothing can be created in, then lift the protection.

    The setup fails without changing anything and works afterwards.
    """
    before = sptmod.game.tree()
    with write_protected(sptmod.game.root):
        failed = sptmod.rpc("init_game_dir")

    assert not failed.succeeded, failed.describe()
    assert sptmod.rpc("init_game_dir").succeeded
    sptmod.check(before, [], exact_modes=True)
