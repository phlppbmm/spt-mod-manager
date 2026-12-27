"""Launching SPT 5.0, whose loader, server and first start need more than SPT 4.

Server, umu and the game are the stubs of the other launch scenarios, in a
folder with the files that tell SPT 5.0 apart.
"""

import json
import zlib
from dataclasses import replace
from pathlib import Path

import pytest

from blackbox.client_files import ORIGINALS, backups, patched_files
from blackbox.conftest import Connect
from blackbox.driver import SptmodBinary
from blackbox.forge import FakeForge
from blackbox.game import GameFolder, build_game, game_client_files, profile_document
from blackbox.isolation import IsolatedEnvironment
from blackbox.json_values import as_object
from blackbox.launch_scenario import LaunchScenario
from blackbox.launch_stubs import LaunchStubs, ReservedPort
from blackbox.layouts import SPT_50, Layout
from blackbox.live_game import LiveGame
from blackbox.new_installation import Creation, offer

# What the official launcher removes before a start, as far as the synthetic game has it.
_CLEANED_UP = ("BattlEye", "ConsistencyInfo", "Logs")
_TAKES_LONG = "The first start after setting up or updating SPT takes several minutes. Do not close the game."


@pytest.fixture(name="spt5")
def spt5_fixture(tmp_path: Path, stubs: LaunchStubs, connect: Connect) -> LaunchScenario:
    """Return a managed SPT 5.0 game whose server asks for .NET 10 and that was never started.

    The folder holds the settings the official launcher writes, with its
    default DLL override, which names only one of the two DLLs.
    """
    game = build_game(tmp_path / "game", SPT_50)
    game.never_started()
    needs = {"runtimeOptions": {"framework": {"name": "Microsoft.NETCore.App", "version": "10.0.0"}}}
    config = f"{SPT_50.runtime}/SPT.Server.Linux.runtimeconfig.json"
    game.write({config: json.dumps(needs).encode()})
    scenario = LaunchScenario.set_up(connect(game), stubs)
    linux: dict[str, object] = {
        "UmuPath": str(stubs.umu),
        "PrefixPath": "/games/prefix",
        "ProtonVersion": "GE-Proton",
        "DefaultEnv": 'WINEDLLOVERRIDES="winhttp=n,b"',
    }
    stubs.write_launcher_settings(game, linux)
    return scenario


@pytest.fixture(name="dotnet")
def dotnet_fixture(tmp_path: Path, environment: IsolatedEnvironment) -> Path:
    """Return an installation of .NET 10 the scenario uses, whatever this machine has."""
    root = tmp_path / "dotnet"
    host = root / "host" / "fxr" / "10.0.9"
    host.mkdir(parents=True)
    (host / "libhostfxr.so").touch()
    framework = root / "shared" / "Microsoft.NETCore.App" / "10.0.9"
    framework.mkdir(parents=True)
    (framework / "Microsoft.NETCore.App.deps.json").write_text("{}", encoding="utf-8")
    environment.extra["DOTNET_ROOT"] = str(root)
    return root


@pytest.mark.usefixtures("dotnet")
def test_spt5_starts_on_patched_files_with_both_dll_overrides_and_can_be_stopped(spt5: LaunchScenario) -> None:
    """Launch and stop the game.

    Without the second override Wine would not load ``version.dll`` from the
    game folder and the game would refuse to run. The game finds its files
    patched the moment it starts. Besides those, their originals beside them
    and the clean-up of the official launcher, nothing in the folder changes.
    """
    before = spt5.sptmod.game.tree()

    launched = spt5.launch()

    assert launched.succeeded, launched.describe()
    game = spt5.stubs.wait_for("game")
    patched = patched_files(SPT_50.spt_version)
    assert spt5.stubs.seen_by(game) == patched
    steps = list(dict.fromkeys(event.step for event in launched.progress))
    assert steps == ["client-files", "server", "waiting", "login", "bundles", "client", "done"]
    percents = [event.percent for event in launched.progress]
    assert percents == sorted(percents)
    assert game.environment["WINEDLLOVERRIDES"] == "winhttp=n,b;version=n,b"
    assert spt5.running_roles() == ["server", "umu", "game"]
    stopped = spt5.stop()
    assert (stopped["server_stopped"], stopped["client_stopped"]) == (True, True)
    assert spt5.running_roles() == []
    spt5.sptmod.check(before.without(_CLEANED_UP).with_files(patched | backups(ORIGINALS)), [], exact_modes=True)


@pytest.mark.usefixtures("dotnet")
def test_going_back_to_the_setup_brings_the_original_game_files_back(spt5: LaunchScenario) -> None:
    """Play, change a profile, go back to the state at setup, then play again.

    A folder put back must not keep files patched for an SPT it may not have
    any more. The next start patches them again.
    """
    game = spt5.sptmod.game
    before = game.tree()
    spt5.arrange_launch()
    spt5.stop()
    game.write_profile(profile_document("Boris"))

    returned = spt5.sptmod.rpc("restore_setup")

    assert "original game files are back" in str(as_object(returned.data)["notice"])
    kept = game.tree()
    copies = [path for path in kept.entries if "/profiles/backups/" in path and path not in before.entries]
    assert len(copies) == 1
    assert not before.without(_CLEANED_UP).differences(kept.without(copies))
    spt5.arrange_launch()
    assert spt5.stubs.seen_by(spt5.stubs.wait_for("game")) == patched_files(SPT_50.spt_version)


def test_joining_a_host_brings_its_mod_files(spt5: LaunchScenario, tmp_path: Path) -> None:
    """Join the server of another installation that offers a mod file, twice.

    The client of SPT 5.0 cannot load a raid without it and does not fetch it
    itself. It lies in the cache the client reads, under its checksum, before
    the game starts. The second launch has nothing left to load.
    """
    stubs, sptmod = spt5.stubs, spt5.sptmod
    content = b"UnityFS\x00" + bytes(range(256))
    stubs.offer_bundle("weapons/big rifle.bundle", content)
    port = ReservedPort()
    host = build_game(tmp_path / "host", SPT_50)
    stubs.prepare(host, port.number)
    stubs.start_server(host)
    sptmod.arrange_rpc("set_fika_settings", role="client", host_address=f"127.0.0.1:{port.number}")

    first = spt5.launch()

    assert first.succeeded, first.describe()
    stored = f"{SPT_50.runtime}/user/cache/bundles/{zlib.crc32(content):08X}/weapons/big rifle.bundle"
    assert sptmod.game.path(stored).read_bytes() == content
    assert any("1 of 1" in event.message and "big rifle" in event.message for event in first.progress)
    stubs.wait_for("game")
    spt5.stop()
    again = spt5.launch()
    assert again.succeeded, again.describe()
    assert not any("big rifle" in event.message for event in again.progress)
    port.release()


@pytest.mark.usefixtures("dotnet")
def test_a_new_installation_can_be_launched_without_the_official_launcher(
    tmp_path: Path,
    sptmod_binary: SptmodBinary,
    forge: FakeForge,
    live_games: dict[Layout, LiveGame],
    connect: Connect,
    stubs: LaunchStubs,
    environment: IsolatedEnvironment,
) -> None:
    """Make a new installation of the own game and launch it, then go back to its setup.

    Nothing the official launcher writes is there: umu-run and Proton are
    found, and umu gets its own prefix. The file list copied with the game
    proves the originals, so the game finds its files patched, and the
    settings of BepInEx that came with SPT stay as they are.
    """
    creation = Creation(tmp_path / "new", sptmod_binary, forge, live_games[SPT_50], offer(forge, SPT_50))
    created = creation.run()
    assert created.succeeded, created.describe()
    sptmod = connect(GameFolder(creation.target, SPT_50))
    stubs.prepare(sptmod.game)
    sptmod.game.path(f"{SPT_50.runtime}/user/Launcher/LauncherSettings.json").unlink()
    sptmod.game.write_profile(profile_document("Nikita"))
    environment.search_path.append(stubs.umu.parent)
    proton = environment.home / ".local/share/umu/compatibilitytools/GE-Proton10-1"
    proton.mkdir(parents=True)
    for name in ("compatibilitytool.vdf", "toolmanifest.vdf", "proton"):
        (proton / name).touch()
    scenario = LaunchScenario(sptmod, stubs)
    settings = sptmod.game.path("BepInEx/config/BepInEx.cfg").read_bytes()

    launched = scenario.launch()

    assert launched.succeeded, launched.describe()
    game = stubs.wait_for("game")
    assert stubs.seen_by(game) == patched_files(SPT_50.spt_version)
    assert game.environment["WINEPREFIX"] == str(environment.home / "Games/umu/umu-default")
    assert game.environment["PROTONPATH"] == str(proton)
    assert game.environment["WINEDLLOVERRIDES"] == "winhttp=n,b;version=n,b"
    assert not sptmod.game.path("ConsistencyInfo").exists()
    assert sptmod.game.path("BepInEx/config/BepInEx.cfg").read_bytes() == settings
    scenario.stop()
    sptmod.arrange_rpc("restore_setup")
    assert {name: sptmod.game.path(name).read_bytes() for name in ORIGINALS} == ORIGINALS


@pytest.mark.usefixtures("dotnet")
def test_a_game_of_the_wrong_version_starts_nothing(spt5: LaunchScenario) -> None:
    """Launch after the game itself was replaced by another version of it.

    The launch names both versions, starts nothing and leaves every file
    alone, because the patches fit one version only.
    """
    game = spt5.sptmod.game
    other = game_client_files(replace(SPT_50, client_build="50000"))["EscapeFromTarkov.exe"]
    game.write({"EscapeFromTarkov.exe": other})
    before = game.tree()

    refused = spt5.launch()

    assert refused.error.code == "LAUNCH_FAILED", refused.describe()
    assert "50000" in refused.error.message
    assert SPT_50.client_build in refused.error.message
    assert [spt5.stubs.started(role) for role in ("server", "umu")] == [[], []]
    spt5.sptmod.check(before, [], exact_modes=True)


def test_spt5_without_dotnet_starts_nothing(
    spt5: LaunchScenario, tmp_path: Path, environment: IsolatedEnvironment
) -> None:
    """Launch where the .NET the server needs is not installed.

    The real server would end at once and say why only on a console nobody
    sees, so the launch names what to install before it starts anything.
    """
    empty = tmp_path / "no dotnet"
    empty.mkdir()
    environment.extra["DOTNET_ROOT"] = str(empty)

    refused = spt5.launch()

    assert refused.error.code == "LAUNCH_FAILED", refused.describe()
    assert "Microsoft.NETCore.App 10.0.0" in refused.error.message
    assert [spt5.stubs.started(role) for role in ("server", "umu")] == [[], []]
    assert spt5.status()["server_running"] is False


@pytest.mark.usefixtures("dotnet")
def test_the_long_first_start_is_reported_until_the_files_are_ready(spt5: LaunchScenario) -> None:
    """Launch a game that generates its files first, let it finish, then close it.

    The launch and the status tell the player to wait. Once the files are
    there the same game goes on without that note, the next launch does not
    bring it up again, and closing the game closes the server as usual.
    """
    spt5.stubs.behave(client="prepares-files")

    launched = spt5.launch()

    assert _TAKES_LONG in launched.progress[-1].message
    game = spt5.stubs.wait_for("game")
    spt5.stubs.wait_until(
        spt5.sptmod.game.path("BepInEx/interop/Assembly-CSharp.dll").exists, "the game generates its files"
    )
    preparing = spt5.status()
    assert (preparing["client_running"], preparing["preparing_files"]) == (True, True)
    spt5.stubs.let_game_finish_its_files()
    spt5.stubs.wait_until(lambda: spt5.status()["preparing_files"] is False, "the files are reported as ready")
    assert spt5.status()["client_running"] is True
    assert spt5.stubs.running("game") == [game]
    spt5.close_game()
    assert spt5.running_roles() == []
    spt5.stubs.behave()
    again = spt5.launch()
    assert _TAKES_LONG not in again.progress[-1].message
    assert as_object(again.data)["server_started"] is True


@pytest.mark.usefixtures("dotnet")
def test_stopping_during_the_long_first_start_closes_everything(spt5: LaunchScenario) -> None:
    """Stop the game while it generates its files, then launch again.

    The player may insist. Nothing keeps running, and because the files are
    not finished the next launch says again that it takes long.
    """
    spt5.stubs.behave(client="prepares-files")
    spt5.arrange_launch()

    stopped = spt5.stop()

    assert (stopped["server_stopped"], stopped["client_stopped"]) == (True, True)
    assert spt5.running_roles() == []
    assert spt5.status()["preparing_files"] is False
    spt5.stubs.behave()
    assert _TAKES_LONG in spt5.launch().progress[-1].message
