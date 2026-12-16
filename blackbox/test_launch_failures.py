"""Launches that fail, are killed, or meet something else in their way.

A launch that fails must say why with a stable code, must not leave programs
behind, and must not stand in the way of the next one.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from blackbox.archives import server_mod
from blackbox.errors import HarnessError
from blackbox.http_server import RecordingServer, Reply
from blackbox.json_values import Json
from blackbox.launch_scenario import LaunchScenario
from blackbox.launch_stubs import LaunchStubs


def _remove_launcher_settings(scenario: LaunchScenario) -> None:
    """Delete the settings the official launcher writes."""
    game = scenario.sptmod.game
    game.path(f"{game.layout.runtime}/user/Launcher/LauncherSettings.json").unlink()


def _name_a_missing_umu(scenario: LaunchScenario) -> None:
    """Let the launcher settings name a program that does not exist."""
    missing = scenario.stubs.umu.with_name("gone")
    scenario.stubs.write_launcher_settings(scenario.sptmod.game, {"UmuPath": str(missing)})


def _server_exits(scenario: LaunchScenario) -> None:
    """Let the server end as soon as it is started."""
    scenario.stubs.behave(server="exits")


def _server_refuses_logins(scenario: LaunchScenario) -> None:
    """Let the server know no account."""
    scenario.stubs.behave(server="refuses-logins")


def _client_exits(scenario: LaunchScenario) -> None:
    """Let umu end with an error as soon as it is started."""
    scenario.stubs.behave(client="exits")


@dataclass(frozen=True)
class Failure:
    """A launch that cannot succeed.

    Attributes:
        arrange: What breaks it.
        code: The error code the app shows its own explanation for.
        request: What the launch asks for besides the defaults.
    """

    arrange: Callable[[LaunchScenario], None]
    code: str
    request: dict[str, Json] = field(default_factory=dict[str, Json])


_SERVER_EXITS = Failure(_server_exits, "LAUNCH_FAILED")
_LOGIN_REFUSED = Failure(_server_refuses_logins, "LOGIN_FAILED")
_CLIENT_EXITS = Failure(_client_exits, "LAUNCH_FAILED")
_NO_SETTINGS = Failure(_remove_launcher_settings, "LAUNCHER_SETTINGS_MISSING")
_NO_UMU = Failure(_name_a_missing_umu, "LAUNCH_FAILED")
_NO_PROFILE = Failure(lambda _: None, "LAUNCH_FAILED", {"profile_id": "68a1f0c2d4e5b6a7c8d9ffff"})


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(_SERVER_EXITS, id="server-exits"),
        pytest.param(_LOGIN_REFUSED, id="server-refuses-the-login"),
        pytest.param(_CLIENT_EXITS, id="client-exits"),
        pytest.param(_NO_SETTINGS, id="no-launcher-settings"),
        pytest.param(_NO_UMU, id="umu-is-missing"),
        pytest.param(_NO_PROFILE, id="unknown-profile"),
    ],
)
def test_a_failed_launch_is_reported_and_the_next_one_works(launchable: LaunchScenario, failure: Failure) -> None:
    """Let a launch fail, then remove the cause and launch again.

    The failure carries its own code and starts no game. Nothing of it may
    stand in the way of the next launch. The programs that failed are closed
    by hand in between, because a server left behind is another test's matter.
    """
    failure.arrange(launchable)

    failed = launchable.launch(**failure.request)

    assert failed.error.code == failure.code, failed.describe()
    assert launchable.running_roles() in ([], ["server"])
    assert launchable.status()["client_running"] is False
    for server in launchable.stubs.running("server"):
        launchable.stubs.end(server)
    launchable.stubs.behave()
    launchable.stubs.write_launcher_settings(launchable.sptmod.game, {"UmuPath": str(launchable.stubs.umu)})
    again = launchable.launch()
    assert again.succeeded, again.describe()
    assert launchable.stubs.wait_for("game")


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(_SERVER_EXITS, id="server-exits"),
        pytest.param(_LOGIN_REFUSED, id="server-refuses-the-login"),
        pytest.param(_CLIENT_EXITS, id="client-exits"),
        pytest.param(_NO_SETTINGS, id="no-launcher-settings"),
        pytest.param(_NO_UMU, id="umu-is-missing"),
    ],
)
def test_a_failed_launch_leaves_no_program_running(launchable: LaunchScenario, failure: Failure) -> None:
    """Let a launch fail after it started the server.

    The player sees no game and has no reason to look for a server, so
    everything the launch started has to be closed again when it reports.
    """
    failure.arrange(launchable)

    failed = launchable.launch()
    if failed.succeeded or len(launchable.stubs.started("server")) != 1:
        raise HarnessError(f"the launch did not fail after starting one server: {failed.describe()}")

    assert launchable.running_roles() == []


def test_the_complaint_of_a_failed_client_can_be_read(launchable: LaunchScenario) -> None:
    """Let umu fail with a message of its own.

    The error names a file in the game folder, and that file holds what umu
    said, because the player has no terminal to see it in. The profile ID is
    the login token and must not be in there.
    """
    launchable.stubs.behave(client="exits")

    error = launchable.launch().error

    logs = [path for path in launchable.sptmod.game.root.iterdir() if str(path) in error.message]
    assert len(logs) == 1, error.message
    text = logs[0].read_text(encoding="utf-8")
    assert "umu: the prefix is broken" in text
    assert "68a1f0c2d4e5b6a7c8d9e0f1" not in text


def test_a_server_address_held_by_another_https_program_is_reported(launchable: LaunchScenario) -> None:
    """Launch while an HTTPS server that is not SPT holds the port.

    The launch is refused with the code for a busy port, starts nothing and
    leaves the other program running.
    """
    stubs = launchable.stubs
    stubs.behave(server="is-no-spt")
    stranger = stubs.start_server(launchable.sptmod.game)
    stubs.behave()

    failed = launchable.launch()

    assert failed.error.code == "SERVER_PORT_BUSY", failed.describe()
    assert str(stubs.port.number) in failed.error.message
    assert stubs.started("server") == [stranger]
    assert launchable.running_roles() == ["server"]


def test_a_plain_http_program_on_the_server_address_stops_the_launch(launchable: LaunchScenario) -> None:
    """Launch while a program without HTTPS holds the port.

    The launch is refused with the code for a busy port and names the port, so
    the player knows what to close. No server is started, because it could not
    listen there and would be blamed for it.
    """
    stubs = launchable.stubs
    with RecordingServer(lambda _: Reply(404)) as stranger:
        port = stranger.origin.rpartition(":")[2]
        stubs.prepare(launchable.sptmod.game, int(port))

        failed = launchable.launch()

    assert failed.error.code == "SERVER_PORT_BUSY", failed.describe()
    assert port in failed.error.message
    assert [stubs.started(role) for role in ("server", "umu")] == [[], []]


def test_a_second_launch_during_the_first_is_refused(launchable: LaunchScenario) -> None:
    """Launch again while the first launch still waits for its server.

    A player clicks twice. The second launch is refused at once and starts
    nothing, and the first one completes as soon as the server answers.
    """
    stubs = launchable.stubs
    stubs.behave(server="waits")
    first = launchable.start_launch()
    stubs.wait_for("server")

    second = launchable.launch()

    assert second.error.code == "LAUNCH_FAILED", second.describe()
    assert "already in progress" in second.error.message
    stubs.let_server_answer()
    completed = first.wait()
    assert completed.succeeded, completed.describe()
    stubs.wait_for("game")
    assert launchable.running_roles() == ["server", "umu", "game"]
    assert [len(stubs.started(role)) for role in ("server", "umu")] == [1, 1]


def test_a_launch_while_the_server_still_closes_is_refused(launchable: LaunchScenario) -> None:
    """Launch again while stopping the game still waits for the server to close.

    The server answers until it is gone, and a game started on it would lose
    it at once. The launch is refused with that reason and starts nothing.
    Once everything is closed, launching works again.
    """
    stubs = launchable.stubs
    stubs.behave(server="closes-slowly")
    launchable.arrange_launch()
    stopping = launchable.sptmod.start_rpc("stop_game")
    stubs.wait_for_closing_server()

    refused = launchable.launch()

    stubs.let_server_close()
    assert refused.error.code == "LAUNCH_FAILED", refused.describe()
    assert "being closed" in refused.error.message
    assert [len(stubs.started(role)) for role in ("server", "umu")] == [1, 1]
    stopped = stopping.wait()
    assert stopped.succeeded, stopped.describe()
    assert launchable.running_roles() == []
    again = launchable.launch()
    assert again.succeeded, again.describe()


def _assert_mods_can_change(scenario: LaunchScenario, directory: Path) -> None:
    """Assert that a mod can be installed and the game folder is consistent."""
    mod = server_mod("Wanted")
    before = scenario.sptmod.game.tree()
    installed = scenario.sptmod.rpc("install_from_archive", archive=str(mod.write_archive(directory)))
    assert installed.succeeded, installed.describe()
    after = before.with_files(mod.installed(scenario.sptmod.game.layout))
    scenario.sptmod.check(after, [("Wanted", "1.0.0", "installed")])


def _assert_next_launch_works(scenario: LaunchScenario, _directory: Path) -> None:
    """Assert that the game can be launched."""
    launched = scenario.launch()
    assert launched.succeeded, launched.describe()


@pytest.mark.parametrize(
    "expectation",
    [
        pytest.param(_assert_mods_can_change, id="mods-can-change"),
        pytest.param(_assert_next_launch_works, id="next-launch-works"),
    ],
)
def test_a_killed_launch_blocks_nothing(
    launchable: LaunchScenario, tmp_path: Path, expectation: Callable[[LaunchScenario, Path], None]
) -> None:
    """Kill sptmod while it waits for the server, as closing the app does.

    Only sptmod itself is killed and the server survives, because it was
    started to outlive its launcher. What sptmod is asked to do next has to
    work as if the launch had never happened.
    """
    stubs: LaunchStubs = launchable.stubs
    stubs.behave(server="waits")
    call = launchable.start_launch()
    stubs.wait_for("server")

    call.process.kill()
    call.process.wait()
    stubs.let_server_answer()

    expectation(launchable, tmp_path)
