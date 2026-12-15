"""Setting up sptmod on a game that is running.

A player may open sptmod for the first time while the server or the game
still runs. Setting up then may either work or be refused, but not leave
something in between.
"""

from pathlib import Path

import pytest

from blackbox.archives import server_mod
from blackbox.conftest import Connect
from blackbox.game import build_game
from blackbox.isolation import IsolatedEnvironment
from blackbox.launch_scenario import LaunchScenario
from blackbox.launch_stubs import LaunchStubs
from blackbox.layouts import SPT_41


@pytest.mark.parametrize("running", ["server", "game"])
def test_setup_while_spt_runs_is_complete_or_refused(
    tmp_path: Path, environment: IsolatedEnvironment, connect: Connect, stubs: LaunchStubs, running: str
) -> None:
    """Set up a modded game, adopting its mod, while its server or the whole game runs.

    The real process list is used. Either the setup records everything, with
    the mod managed and nothing pending, or it says that the game is running
    and has written nothing at all, not even bookkeeping. No file changes, no
    program is closed, and once everything has ended the mod can be managed.
    """
    environment.extra["SPTMOD_PROCESS_SCAN"] = "on"
    stubs.behave(visible=True)
    mod = server_mod("Realism", "2.1.0")
    sptmod = connect(build_game(tmp_path / "game", SPT_41))
    sptmod.game.place(mod)
    stubs.prepare(sptmod.game)
    scenario = LaunchScenario(sptmod, stubs)
    if running == "server":
        stubs.start_server(sptmod.game)
    else:
        scenario.undisturbed(scenario.launch)
        stubs.wait_for("game")
    roles = scenario.running_roles()
    before, names = sptmod.game.tree(), {path.name for path in sptmod.game.root.iterdir()}

    setup = sptmod.rpc("init_game_dir", adopt=True)

    assert scenario.running_roles() == roles
    if setup.succeeded:
        sptmod.check(before, [("Realism", "2.1.0", "installed")], exact_modes=True)
    else:
        assert setup.error.code == "GAME_RUNNING", setup.describe()
        assert {path.name for path in sptmod.game.root.iterdir()} == names
        assert not before.differences(sptmod.game.tree(), exact_modes=True)
    for role in ("game", "server"):
        for stub in stubs.running(role):
            stubs.end(stub)
    stubs.wait_for_helpers()
    if not setup.succeeded:
        assert scenario.undisturbed(lambda: sptmod.rpc("init_game_dir", adopt=True)).succeeded
    disabled = scenario.undisturbed(lambda: sptmod.rpc("disable_mod", name="Realism"))
    assert disabled.succeeded, disabled.describe()
    sptmod.check(before.without(mod.installed(SPT_41)), [("Realism", "2.1.0", "disabled")])
