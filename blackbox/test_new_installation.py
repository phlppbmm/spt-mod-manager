"""Finding the player's own game and making a complete new SPT installation from it."""

from collections.abc import Callable
from pathlib import Path

import pytest

from blackbox.archives import combined_mod
from blackbox.conftest import Connect
from blackbox.driver import Sptmod, SptmodBinary
from blackbox.forge import FakeForge
from blackbox.game import GameFolder, build_game
from blackbox.http_server import Fault
from blackbox.json_values import Json, as_list, as_object, as_text
from blackbox.layouts import SPT_41, Layout
from blackbox.live_game import (
    SPT_50,
    Fingerprint,
    LiveGame,
    assert_untouched,
    build_live_game,
    fingerprint,
    steam_library_game,
    wine_prefix_game,
)
from blackbox.new_installation import Creation, Offer, install_mod, offer


@pytest.fixture
def player(tmp_path: Path, connect: Connect) -> Sptmod:
    """Return the binary of a player without any SPT, started in a folder of documents."""
    documents = tmp_path / "documents"
    documents.mkdir()
    return connect(GameFolder(documents, SPT_41))


def _in_steam(home: Path, elsewhere: Path) -> LiveGame:
    return steam_library_game(home, elsewhere / "SteamLibrary")


def _in_wine(home: Path, elsewhere: Path) -> LiveGame:
    del elsewhere
    return wine_prefix_game(home / ".wine")


@pytest.mark.parametrize(
    ("install", "origin"),
    [
        pytest.param(_in_steam, "Steam", id="steam-library-on-another-disk"),
        pytest.param(_in_wine, "Wine", id="wine-prefix"),
    ],
)
@pytest.mark.usefixtures("offered")
def test_the_own_game_is_found(
    tmp_path: Path, player: Sptmod, install: Callable[[Path, Path], LiveGame], origin: str
) -> None:
    """Install the game where players have it and look for it through RPC and CLI.

    Both name the folder, the version and where it was found, and say that it
    fits the newest SPT. Creating without naming a game then takes it, because
    a player with one game should not have to know its folder.
    """
    game = install(player.environment.home, tmp_path)
    before = fingerprint(game.root)

    found = [as_object(entry) for entry in as_list(player.rpc("find_live_clients", path=None).data)]
    listed = player.cli("new", "games")
    created = player.cli("new", "create", str(tmp_path / "SPT"), "--yes")

    assert [(entry["path"], entry["build"], entry["origin"]) for entry in found] == [
        (str(game.root), int(SPT_41.client_build), origin)
    ]
    assert listed.exit_code == 0, listed.describe()
    assert origin in listed.output
    assert "Your game fits" in " ".join(listed.output.split())
    assert created.exit_code == 0, created.describe()
    assert_untouched(game.root, before)


def test_no_game_on_the_computer(player: Sptmod, tmp_path: Path) -> None:
    """Look for a game where there is none, then try to create an installation anyway.

    Looking is no error and says what to do instead; creating is refused with
    the same advice and makes no folder.
    """
    listed = player.cli("new", "games")
    created = player.cli("new", "create", str(tmp_path / "SPT"), "--yes")

    assert as_list(player.rpc("find_live_clients", path=None).data) == []
    assert listed.exit_code == 0, listed.describe()
    assert "No Escape from Tarkov was found" in listed.output
    assert "--game" in listed.output
    assert created.exit_code == 23, created.describe()
    assert "--game" in created.errors
    assert not (tmp_path / "SPT").exists()


@pytest.mark.usefixtures("offered")
def test_a_folder_picked_by_hand(player: Sptmod, live_game: LiveGame) -> None:
    """Judge a game in a folder no search would look in, as the app does after the player picked it.

    Without a folder for the installation there is nothing to start yet, but
    the verdict on the game has to be there.
    """
    plan = as_object(player.rpc("plan_new_installation", path=None, source=str(live_game.root)).data)

    assert as_object(plan["source"])["path"] == str(live_game.root)
    assert (plan["verdict"], plan["ready"]) == ("fits", False)
    assert plan["problem"]


def _seen(folder: Path) -> Fingerprint | None:
    return fingerprint(folder) if folder.exists() else None


def _spt_folder(root: Path) -> Path:
    return build_game(root / "spt").root


def _holiday_folder(root: Path) -> Path:
    (root / "holiday").mkdir()
    (root / "holiday/photo.jpg").write_bytes(b"jpg")
    return root / "holiday"


def _missing_folder(root: Path) -> Path:
    return root / "gone"


def _half_updated_game(root: Path) -> Path:
    game = build_live_game(root / "updating")
    (game.root / "ConsistencyInfo").write_text('{"Version": "0.16.9.5.41000", "Entries": []}', "utf-8")
    return game.root


@pytest.mark.parametrize(
    ("make", "words"),
    [
        pytest.param(_spt_folder, "is an SPT installation, not the original", id="an-spt-installation"),
        pytest.param(_holiday_folder, "does not contain Escape from Tarkov", id="any-other-folder"),
        pytest.param(_missing_folder, "is not a folder", id="a-missing-folder"),
        pytest.param(_half_updated_game, "Finish the update", id="a-game-in-the-middle-of-an-update"),
    ],
)
@pytest.mark.usefixtures("offered")
def test_a_folder_that_holds_no_usable_game(
    tmp_path: Path, player: Sptmod, make: Callable[[Path], Path], words: str
) -> None:
    """Name a folder that is no live game, through RPC and CLI.

    The answer says in plain words what the folder is instead, and neither
    that folder nor the one for the installation is written to.
    """
    source = make(tmp_path)
    before = _seen(source)
    target = tmp_path / "SPT"

    result = player.rpc("plan_new_installation", path=None, source=str(source), target=str(target))
    typed = player.cli("new", "create", str(target), "--game", str(source), "--yes")

    assert result.error.code == "LIVE_CLIENT_UNUSABLE"
    assert words in result.error.message
    assert typed.exit_code == 23, typed.describe()
    assert words in " ".join(typed.errors.split())
    assert not target.exists()
    assert _seen(source) == before


@pytest.mark.parametrize(
    ("build", "verdict", "advice"),
    [
        pytest.param("41999", "newer", "cannot turn the game back", id="newer-than-spt-needs"),
        pytest.param("40000", "too_old", "Update the game first", id="too-old-for-spt"),
    ],
)
@pytest.mark.usefixtures("offered")
def test_a_game_of_another_build(tmp_path: Path, player: Sptmod, build: str, verdict: str, advice: str) -> None:
    """Plan and create from a game that does not fit the release.

    The plan is not ready and names both builds and what to do; creating is
    refused through RPC and CLI alike, and nothing at all is written.
    """
    source = build_live_game(tmp_path / "live", build).root
    before = fingerprint(source)
    target = tmp_path / "SPT"
    request: dict[str, Json] = {"path": None, "source": str(source), "target": str(target)}

    plan = as_object(player.rpc("plan_new_installation", **request).data)
    created = player.rpc("create_new_installation", spt_version=SPT_41.spt_version, **request)
    typed = player.cli("new", "create", str(target), "--game", str(source), "--yes")

    assert (plan["verdict"], plan["ready"]) == (verdict, False)
    said = " ".join(typed.errors.split())
    for text in (as_text(plan["message"]), as_text(plan["problem"]), created.error.message, said):
        assert build in text
        assert SPT_41.client_build in text
        assert advice in text
    assert typed.exit_code != 0
    assert not target.exists()
    assert_untouched(source, before)


def _by_rpc(creation: Creation) -> None:
    result = creation.run()
    assert as_object(result.data)["game_dir"] == str(creation.target)
    steps = list(dict.fromkeys(event.step for event in result.progress))
    planned = ["check", "copy", "download", "extract", "setup"]
    assert steps == planned


def _by_cli(creation: Creation) -> None:
    result = creation.start_cli().wait()
    assert result.exit_code == 0, result.describe()
    assert f"SPT {creation.offered.layout.spt_version} is ready in {creation.target}" in result.output


@pytest.mark.parametrize("create", [pytest.param(_by_rpc, id="rpc"), pytest.param(_by_cli, id="cli")])
@pytest.mark.parametrize("layout", [pytest.param(SPT_41, id="spt-4.1"), pytest.param(SPT_50, id="spt-5.0")])
def test_a_complete_installation(
    tmp_path: Path,
    sptmod_binary: SptmodBinary,
    forge: FakeForge,
    live_games: dict[Layout, LiveGame],
    layout: Layout,
    create: Callable[[Creation], None],
) -> None:
    """Create a whole installation and use it.

    It holds the game with the release over it and without logs and backups,
    is set up, and takes a mod; list, status and history agree. The live game
    keeps every byte, time and mode, and a second creation in the finished
    folder is refused.
    """
    game = live_games[layout]
    before = fingerprint(game.root)
    creation = Creation(tmp_path / "new", sptmod_binary, forge, game, offer(forge, layout))
    planned = as_object(creation.plan().data)

    create(creation)

    assert planned["ready"] is True, planned
    creation.assert_complete()
    assert as_object(creation.installation.rpc("status").data)["spt_version"] == layout.spt_version
    mod = combined_mod("Realism")
    install_mod(creation.installation, mod, tmp_path)
    for command in ("list", "history"):
        shown = creation.installation.cli(command)
        assert shown.exit_code == 0, shown.describe()
        assert mod.name in shown.output
    assert creation.installation.cli("status").exit_code == 0
    installed = creation.installation.game.tree()
    assert creation.run().error.code == "INSTALLATION_TARGET_UNUSABLE"
    creation.installation.check(installed, [(mod.name, mod.version, "installed")])
    assert_untouched(game.root, before)


def test_the_newest_release_is_offered_first(forge: FakeForge, player: Sptmod, offered: Offer) -> None:
    """List the releases with an older and an unavailable one published after the newest.

    The highest version comes first whatever its date, and a release without a
    download is no choice at all.
    """
    older = Layout(SPT_41.runtime, "4.1.1", SPT_41.client_build)
    offer(forge, older)
    forge.publish_release("4.1.9", SPT_41.client_build, b"", downloadable=False)

    releases = [as_object(entry) for entry in as_list(player.rpc("list_installable_releases", path=None).data)]

    assert [entry["spt_version"] for entry in releases] == ["4.1.2", "4.1.1"]
    assert releases[0]["client_build"] == int(SPT_41.client_build)
    assert releases[0]["download_size"] == len(offered.release.archive)


@pytest.fixture
def from_mirrors(
    tmp_path: Path, sptmod_binary: SptmodBinary, forge: FakeForge, live_games: dict[Layout, LiveGame]
) -> Creation:
    """Return a new installation of SPT 5.0, which only two mirrors have."""
    return Creation(tmp_path / "new", sptmod_binary, forge, live_games[SPT_50], offer(forge, SPT_50))


_WRONG = Fault(other_body=b"PK\x03\x04 another file")


def test_a_mirror_with_a_wrong_file_is_passed_over(from_mirrors: Creation, forge: FakeForge) -> None:
    """Only the checksum tells the wrong file apart; the second mirror has the right one."""
    forge.inject(from_mirrors.offered.release.mirror_paths[0], _WRONG)

    result = from_mirrors.run()

    assert as_object(result.data)["game_dir"] == str(from_mirrors.target)
    from_mirrors.assert_complete()


def test_wrong_files_on_every_mirror_are_not_used(from_mirrors: Creation, forge: FakeForge) -> None:
    """Creating is refused in words about SPT, and completes once a mirror has the right file."""
    paths = from_mirrors.offered.release.mirror_paths
    for path in paths:
        forge.inject(path, _WRONG)

    refused = from_mirrors.run()

    assert refused.error.code == "ARCHIVE_ERROR", refused.describe()
    from_mirrors.assert_unfinished()
    for path in paths:
        forge.heal(path)
    from_mirrors.assert_continues()
