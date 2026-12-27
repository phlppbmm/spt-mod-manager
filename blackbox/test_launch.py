"""Launching the game with sptmod and stopping it again.

Server, umu and the game are stubs. The server speaks HTTPS with a
self-signed certificate on a free port, and every stub notes how it was
started. Except where a scenario is about the process list of the machine,
sptmod does not look at it, so nothing else running here has an influence.
"""

from collections.abc import Callable
from itertools import groupby
from pathlib import Path

import pytest

from blackbox.archives import ModBuild, server_mod
from blackbox.client_files import CLEANED_UP
from blackbox.conftest import Connect
from blackbox.errors import HarnessError
from blackbox.game import DEFAULT_PROFILE_ID, GameFolder, build_game
from blackbox.isolation import IsolatedEnvironment
from blackbox.json_values import Json, as_object
from blackbox.launch_scenario import LaunchScenario
from blackbox.launch_stubs import LaunchStubs, ReservedPort
from blackbox.layouts import SPT_41

_NOTHING_RUNS: dict[str, Json] = {
    "server_running": False,
    "client_running": False,
    "server_pid": 0,
    "client_pid": 0,
    "profile_id": "",
    "server_stoppable": False,
    "client_stoppable": False,
    "preparing_files": False,
}


def _client_arguments(umu: Path, game: GameFolder, port: int) -> list[str]:
    """Return the command line the official launcher uses to start the game."""
    backend = f"{{'BackendUrl':'https://127.0.0.1:{port}','Version':'live','MatchingVersion':'live'}}"
    return [
        str(umu),
        str(game.path("EscapeFromTarkov.exe")),
        "-force-gfx-jobs",
        "native",
        f"-token={DEFAULT_PROFILE_ID}",
        f"-config={backend}",
    ]


def _other_server(directory: Path, stubs: LaunchStubs) -> tuple[GameFolder, ReservedPort]:
    """Start the server of a second installation and return it with its port."""
    port = ReservedPort()
    other = build_game(directory / "other", SPT_41)
    stubs.prepare(other, port.number)
    stubs.start_server(other)
    return other, port


def test_launch_starts_server_and_game_and_stop_closes_both(
    game: GameFolder, stubs: LaunchStubs, connect: Connect, tmp_path: Path
) -> None:
    """Launch, ask for the status, and stop, next to the server of another installation.

    Progress runs through the phases the app shows. Server and game start in
    the folders, with the arguments and with the settings the official
    launcher would use, and the profile is signed in. Stopping closes those
    two with everything below them and nothing else, and playing leaves the
    game folder as it was. For SPT 5 sptmod looks after the game files and the
    mod files of the server too, and removes what its official launcher removes.
    """
    _, other_port = _other_server(tmp_path, stubs)
    scenario = LaunchScenario.set_up(connect(game), stubs)
    linux: dict[str, object] = {
        "UmuPath": str(stubs.umu),
        "PrefixPath": "/games/my prefix",
        "ProtonVersion": "GE-Proton",
        "LaunchSettings": "DXVK_HUD=\"fps, memory\" -window 'two words'",
    }
    stubs.write_launcher_settings(game, linux)
    before = game.tree()

    launched = scenario.launch()

    result = as_object(launched.data)
    umu = stubs.wait_for("umu")
    server = next(stub for stub in stubs.started("server") if stub.pid == result["server_pid"])
    assert (result["client_pid"], result["server_started"], result["nickname"]) == (umu.pid, True, "Nikita")
    steps = [step for step, _ in groupby(event.step for event in launched.progress)]
    is_spt5 = game.layout.is_il2cpp
    own_steps = ["client-files", "server", "waiting", "login", "bundles", "client", "done"]
    assert steps == (own_steps if is_spt5 else ["server", "waiting", "login", "client", "done"])
    percents = [event.percent for event in launched.progress]
    assert percents == sorted(percents) and percents[-1] == 100
    assert server.folder == game.path(game.layout.runtime)
    assert server.arguments == [str(game.path(f"{game.layout.runtime}/SPT.Server.Linux"))]
    assert umu.folder == game.root
    assert umu.arguments == [*_client_arguments(stubs.umu, game, stubs.port.number), "-window", "two words"]
    expected = {"WINEPREFIX": "/games/my prefix", "PROTONPATH": "GE-Proton", "DXVK_HUD": "fps, memory"}
    assert {name: umu.environment.get(name) for name in expected} == expected
    assert umu.environment.get("__NV_DISABLE_EXPLICIT_SYNC") == "1"
    assert stubs.logins() == ["nikita"]
    assert scenario.status() == {
        "server_running": True,
        "client_running": True,
        "server_pid": server.pid,
        "client_pid": umu.pid,
        "profile_id": DEFAULT_PROFILE_ID,
        "server_stoppable": True,
        "client_stoppable": True,
        "preparing_files": False,
    }

    stubs.wait_for("game")
    stopped = scenario.stop()

    assert (stopped["server_stopped"], stopped["client_stopped"]) == (True, True)
    stubs.wait_for_helpers()
    assert scenario.running_roles() == ["server"]
    assert stubs.running("server")[0].pid != server.pid
    assert scenario.status() == _NOTHING_RUNS
    scenario.sptmod.check(before.without(CLEANED_UP) if is_spt5 else before, [], exact_modes=True)
    other_port.release()


def test_closing_the_game_closes_the_server(launchable: LaunchScenario) -> None:
    """Close the game itself instead of stopping it through sptmod.

    The server sptmod started for it has to end as well, nothing is reported
    as running afterwards, and the next launch starts a server of its own.
    """
    launchable.arrange_launch()

    launchable.close_game()

    assert launchable.running_roles() == []
    assert launchable.status() == _NOTHING_RUNS
    assert as_object(launchable.launch().data)["server_started"] is True


def _assert_next_launch_reuses_the_server(scenario: LaunchScenario) -> None:
    """Assert that the server still runs and the next launch plays on it."""
    assert scenario.running_roles() == ["server"]
    assert as_object(scenario.launch().data)["server_started"] is False
    assert scenario.running_roles().count("server") == 1


def _assert_server_can_be_stopped(scenario: LaunchScenario) -> None:
    """Assert that the app offers to close the server and that doing so works."""
    assert scenario.status()["server_stoppable"] is True
    assert scenario.stop()["server_stopped"] is True
    assert scenario.running_roles() == []


@pytest.mark.parametrize(
    "expectation",
    [
        pytest.param(_assert_next_launch_reuses_the_server, id="next-launch-reuses-it"),
        pytest.param(_assert_server_can_be_stopped, id="it-can-be-stopped"),
    ],
)
def test_a_server_that_outlives_the_game_stays_under_control(
    launchable: LaunchScenario, expectation: Callable[[LaunchScenario], None]
) -> None:
    """Launch with closing the server switched off, then close the game.

    The server stays, as the player asked for; it still was sptmod that
    started it, so the next launch uses it and the app can close it.
    """
    launchable.arrange_launch(stop_server_on_exit=False)

    launchable.close_game()

    expectation(launchable)


def test_a_server_that_already_runs_is_used_and_left_alone(launchable: LaunchScenario) -> None:
    """Start the server by hand, then launch and stop through sptmod.

    No second server is started, and stopping closes the game only, because
    the server belongs to whoever started it.
    """
    server = launchable.stubs.start_server(launchable.sptmod.game)

    launched = launchable.launch()

    assert as_object(launched.data)["server_started"] is False
    assert "server" not in [event.step for event in launched.progress]
    launchable.stubs.wait_for("game")
    stopped = launchable.stop()
    assert (stopped["server_stopped"], stopped["client_stopped"]) == (False, True)
    assert launchable.running_roles() == ["server"]
    assert launchable.stubs.running("server") == [server]


def test_joining_a_host_starts_only_the_game(launchable: LaunchScenario, tmp_path: Path) -> None:
    """Join the server of another installation as a Fika client.

    The game is pointed at that server and no local one is started; stopping
    closes the game and leaves the host running.
    """
    _, port = _other_server(tmp_path, launchable.stubs)
    sptmod = launchable.sptmod
    sptmod.arrange_rpc("set_fika_settings", role="client", host_address=f"127.0.0.1:{port.number}")

    launched = launchable.launch()

    assert as_object(launched.data)["server_started"] is False
    game = launchable.stubs.wait_for("umu")
    assert game.arguments == _client_arguments(launchable.stubs.umu, sptmod.game, port.number)
    launchable.stubs.wait_for("game")
    assert launchable.stop()["client_stopped"] is True
    assert launchable.running_roles() == ["server"]
    port.release()


def test_mods_cannot_change_while_the_game_runs(
    launchable: LaunchScenario, environment: IsolatedEnvironment, tmp_path: Path
) -> None:
    """Try to change mods and to launch again during a game, then after it.

    This one looks at the real process list. Everything is refused with the
    code for a running game and changes nothing. Once the game is stopped the
    same calls succeed. A server started by hand counts as well, but is not
    offered for stopping.
    """
    environment.extra["SPTMOD_PROCESS_SCAN"] = "on"
    stubs, sptmod = launchable.stubs, launchable.sptmod
    stubs.behave(visible=True)
    installed, wanted = server_mod("Installed"), server_mod("Wanted")
    archive = str(wanted.write_archive(tmp_path))
    first = str(installed.write_archive(tmp_path))
    assert launchable.undisturbed(lambda: sptmod.rpc("install_from_archive", archive=first)).succeeded
    before = sptmod.game.tree()
    assert launchable.undisturbed(launchable.launch).succeeded
    stubs.wait_for("game")

    refused = [
        sptmod.rpc("install_from_archive", archive=archive),
        sptmod.rpc("disable_mod", name="Installed"),
        sptmod.rpc("remove_mod", name="Installed"),
        launchable.launch(),
    ]

    assert [result.error.code for result in refused] == ["GAME_RUNNING"] * len(refused)
    sptmod.check(before, [("Installed", "1.0.0", "installed")])
    assert launchable.running_roles() == ["server", "umu", "game"]
    launchable.stop()
    assert launchable.running_roles() == []
    assert launchable.undisturbed(lambda: sptmod.rpc("install_from_archive", archive=archive)).succeeded
    after = before.with_files(wanted.installed(sptmod.game.layout))
    sptmod.check(after, [("Installed", "1.0.0", "installed"), ("Wanted", "1.0.0", "installed")])

    stubs.start_server(sptmod.game)
    assert sptmod.rpc("disable_mod", name="Wanted").error.code == "GAME_RUNNING"
    status = launchable.status()
    assert (status["server_running"], status["server_stoppable"]) == (True, False)


def _install_two_mods(scenario: LaunchScenario, directory: Path) -> tuple[ModBuild, ModBuild]:
    """Install one mod that stays on and one that is disabled, and return both."""
    active, parked = server_mod("Active"), server_mod("Parked")
    for mod in (active, parked):
        scenario.sptmod.arrange_rpc("install_from_archive", archive=str(mod.write_archive(directory)))
    scenario.sptmod.arrange_rpc("disable_mod", name="Parked")
    return active, parked


def _set_entry(name: str, enabled: bool) -> Json:
    return {"forge_id": "", "name": name, "version": "1.0.0", "enabled": enabled}


def test_a_profile_is_launched_with_its_mod_set(launchable: LaunchScenario, tmp_path: Path) -> None:
    """Bind the profile to a set that swaps the two installed mods, then launch.

    The mods are the ones of the set before the server starts, and the player
    sees that phase first. Skipping the set on the next launch leaves the mods
    as they are.
    """
    sptmod = launchable.sptmod
    active, parked = _install_two_mods(launchable, tmp_path)
    layout = sptmod.game.layout
    expected = sptmod.game.tree().without(active.installed(layout)).with_files(parked.installed(layout))
    entries: list[Json] = [_set_entry("Active", False), _set_entry("Parked", True)]
    sptmod.arrange_rpc("save_mod_set", name="Raid", entries=entries)
    sptmod.arrange_rpc("bind_profile_set", profile_id=DEFAULT_PROFILE_ID, set_name="Raid")

    launched = launchable.launch()

    assert launched.succeeded, launched.describe()
    steps = [step for step, _ in groupby(event.step for event in launched.progress)]
    assert steps == ["modset", "server", "waiting", "login", "client", "done"]
    states = [("Active", "1.0.0", "disabled"), ("Parked", "1.0.0", "enabled")]
    sptmod.check(expected, states)
    launchable.stop()

    sptmod.arrange_rpc("disable_mod", name="Parked")
    assert launchable.launch(mod_set="skip").succeeded
    without = expected.without(parked.installed(layout))
    sptmod.check(without, [("Active", "1.0.0", "disabled"), ("Parked", "1.0.0", "disabled")])


def test_an_incomplete_mod_set_starts_nothing(launchable: LaunchScenario, tmp_path: Path) -> None:
    """Bind the profile to a set naming a mod that is not installed, then launch.

    The launch is refused, names the missing mod, and neither changes mods nor
    starts a program. Accepting the gap applies the rest and starts the game.
    """
    sptmod = launchable.sptmod
    active, _ = _install_two_mods(launchable, tmp_path)
    before = sptmod.game.tree()
    sptmod.arrange_rpc("save_mod_set", name="Raid", entries=[_set_entry("Absent", True), _set_entry("Active", False)])
    sptmod.arrange_rpc("bind_profile_set", profile_id=DEFAULT_PROFILE_ID, set_name="Raid")

    refused = launchable.launch().error

    assert (refused.code, refused.details["missing"]) == ("MOD_SET_INCOMPLETE", ["Absent"])
    assert [launchable.stubs.started(role) for role in ("server", "umu")] == [[], []]
    sptmod.check(before, [("Active", "1.0.0", "installed"), ("Parked", "1.0.0", "disabled")])
    assert launchable.launch(mod_set="ignore_missing").succeeded
    sptmod.check(
        before.without(active.installed(sptmod.game.layout)),
        [("Active", "1.0.0", "disabled"), ("Parked", "1.0.0", "disabled")],
    )


@pytest.mark.parametrize(
    "library_path",
    [pytest.param(None, id="user-has-none"), pytest.param("/opt/player/lib", id="user-has-one")],
)
def test_started_programs_get_the_environment_of_the_player(
    launchable: LaunchScenario, environment: IsolatedEnvironment, library_path: str | None
) -> None:
    """Launch with and without a library path of the player's own.

    Every program sptmod starts has to see exactly that path and no variable
    of PyInstaller, or it loads the libraries bundled with sptmod instead of
    its own. The process watching the game is not covered: a packaged watcher
    would be sptmod itself and set these variables anew.
    """
    if library_path is not None:
        environment.extra["LD_LIBRARY_PATH"] = library_path
    wanted = {name: value for name, value in environment.variables().items() if _is_loader_variable(name)}
    launchable.stubs.record_git()

    launchable.arrange_launch()
    launchable.sptmod.arrange_rpc("status")

    started = [stub for role in ("git", "server", "umu") for stub in launchable.stubs.started(role)]
    if {stub.role for stub in started} != {"git", "server", "umu"}:
        raise HarnessError(f"not every program was started: {started}")
    changed = {
        stub.role: found
        for stub in started
        if (found := {name: value for name, value in stub.environment.items() if _is_loader_variable(name)}) != wanted
    }
    assert not changed, f"expected {wanted}, got {changed}"


def _is_loader_variable(name: str) -> bool:
    """Return whether ``name`` steers library loading or belongs to PyInstaller."""
    return name.startswith(("LD_", "_PYI", "_MEI", "PYINSTALLER"))
