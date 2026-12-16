"""Files nobody recorded in the folder of a mod come back with the mod.

Presets, caches and everything else a mod or its player writes into the folder
of the mod while playing is hours of work, and no archive has it. Taking a mod
out has to leave nothing in the folder for the game to load, and putting it
back has to bring every one of those files back as it was. Each test compares
the complete game folder, files, links and permissions, with the one before.
"""

import json
from collections.abc import Callable
from pathlib import Path

import pytest
import respx

from conftest import clean_repo_at
from fixture_types import ClientFactory, MakeArchive
from forge_install_env import echo_dependencies, mock_download, seed_target
from game_sequences import (
    ForgeShelf,
    Surface,
    git,
    legacy_take_out,
    mod_archive,
    mod_states,
    through_cli,
    through_rpc,
    through_services,
    write_files,
)
from introduced_game import GOOD, build_game
from introduction import return_to_setup, set_up
from localsource_builds import write_build
from modded_installations import changed_by_setup, changes_between, everything
from players_files import (
    CLIENT,
    CLIENT_PRESET,
    PLAYERS_FILES,
    PRESET,
    SERVER,
    assert_nothing_blocks,
    cool_folders,
    in_layout,
    release,
    whole_release,
    write_players_files,
)
from spt_database import write_vanilla_database
from sptmod.core import services

pytestmark = pytest.mark.timeout(60)

SURFACES = pytest.mark.parametrize(
    "surface", [through_services, through_rpc, through_cli], ids=["service", "rpc", "cli"]
)

type TakeOut = Callable[[Path], object]
type Install = Callable[[], object]


def _disable(root: Path) -> object:
    """Disable CoolMod."""
    return services.disable_mod(root, "CoolMod")


def _remove(root: Path) -> object:
    """Remove CoolMod and leave the profiles alone."""
    return services.remove_mod(root, "CoolMod")


def _remove_and_clean(root: Path) -> object:
    """Remove CoolMod together with its content in the profiles."""
    return services.remove_mod(root, "CoolMod", clean_profiles=True)


def _with_neighbour(root: Path, work: Path) -> Path:
    """Set ``root`` up with the unrelated mod Neighbour."""
    write_vanilla_database(root)
    clean_repo_at(root)
    neighbour = {f"{SERVER.replace('CoolMod', 'Neighbour')}/mod.js": "neighbour"}
    services.install_from_archive(root, mod_archive(work / "neighbour", "Neighbour", "1.0.0", neighbour))
    return root


@pytest.fixture
def shelf(
    respx_router: respx.MockRouter, client_factory: ClientFactory, db_path: Path, tmp_path: Path
) -> ForgeShelf:
    """A Forge that recommends whatever release a test published last."""
    return ForgeShelf(respx_router, client_factory(), db_path, tmp_path / "releases")


@pytest.fixture
def game(fake_game_dir: Path, tmp_path: Path) -> Path:
    """A game folder of SPT 4.0 in which one unrelated mod, Neighbour, is installed."""
    return _with_neighbour(fake_game_dir, tmp_path)


@pytest.fixture(params=["fake_game_dir", "fake_game_dir_runtime"], ids=["SPT", "SPT_Runtime"])
def played(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    """A game folder, once per layout, with CoolMod and all the files the player has next to it."""
    folder: Path = request.getfixturevalue(str(request.param))
    root = _with_neighbour(folder, tmp_path)
    services.install_from_archive(root, mod_archive(tmp_path / "cool", "CoolMod", "1.0.0", release()))
    write_players_files(root)
    return root


# --- disabling and enabling ---------------------------------------------------


@SURFACES
def test_disabling_and_enabling_brings_every_file_back(played: Path, surface: Surface) -> None:
    """Turn the mod off and on in a folder full of unrecorded files; the folder is the one before.

    While the mod is off none of its folders is left, or the game would load
    what is in them. The files hold binary data, line endings, spaces and
    foreign scripts in their names, a script and links.
    """
    before = everything(played)

    surface(played, "disable", "CoolMod")
    assert not cool_folders(played)
    assert_nothing_blocks(played)
    surface(played, "enable", "CoolMod")

    assert not changes_between(before, everything(played))
    assert_nothing_blocks(played)


def test_every_round_brings_back_what_the_player_had_last(played: Path) -> None:
    """Change, add and delete presets between three rounds; each round returns the latest ones.

    Files of an earlier round must neither replace newer ones nor bring back
    what the player has deleted since.
    """
    for session in ("first", "second", "third"):
        write_files(
            played,
            {in_layout(played, PRESET): f"changed in the {session} session", f"{CLIENT}/{session}.json": session},
        )
        (played / in_layout(played, f"{SERVER}/Presets/Größe – 測試.json")).unlink(missing_ok=True)
        before = everything(played)

        services.disable_mod(played, "CoolMod")
        assert not cool_folders(played)
        services.enable_mod(played, "CoolMod")

        assert not changes_between(before, everything(played)), session
        (played / CLIENT / f"{session}.json").unlink()


def test_files_that_came_back_belong_to_the_player_again(played: Path) -> None:
    """After enabling, the files count neither as files of the mod nor as changes to it.

    Recorded as part of the mod they would be deleted by its next update. A
    later edit of one is the player's business, so nothing reports it.
    """
    services.disable_mod(played, "CoolMod")
    services.enable_mod(played, "CoolMod")
    write_files(played, {in_layout(played, PRESET): "edited after enabling"})

    recorded = set(git(played, "ls-files", "-z").split("\0"))
    files = {file.path.as_posix() for file in services.mod_files(played, "CoolMod")}
    report = services.status(played)

    assert (played / in_layout(played, PRESET)).is_file()
    assert (played / CLIENT_PRESET).is_file()
    players = {in_layout(played, path) for path in PLAYERS_FILES}
    assert recorded.isdisjoint(players)
    assert files == {in_layout(played, path) for path in whole_release()}
    assert not report.modified_mod_settings
    assert not report.manual_mods


def test_an_update_after_enabling_keeps_the_files(game: Path, shelf: ForgeShelf) -> None:
    """Disable, enable, update and take the round again: only the files of the release change.

    An update deletes the files of the old release the new one has no more, and
    the files that came back must not count among those.
    """
    shelf.install(game, "CoolMod", "1.0.0", {**release(), f"{SERVER}/dropped.js": "only in 1.0.0"})
    write_players_files(game)
    before = everything(game)
    services.disable_mod(game, "CoolMod")
    services.enable_mod(game, "CoolMod")

    shelf.upgrade(game, "CoolMod", "2.0.0", release("2.0.0"))

    after = everything(game)
    changed = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
    assert changed == {*whole_release(), f"{SERVER}/dropped.js"}
    services.disable_mod(game, "CoolMod")
    assert not cool_folders(game)
    services.enable_mod(game, "CoolMod")
    assert not changes_between(after, everything(game))


def test_a_link_to_a_folder_elsewhere_comes_back_as_a_link(game: Path, shelf: ForgeShelf, tmp_path: Path) -> None:
    """A player keeps the presets in another place and links to them from the mod.

    The link goes and comes back with the mod. What it points at is not part of
    the game folder, so nothing in it is ever touched.
    """
    shelf.install(game, "CoolMod", "1.0.0", release())
    write_files(tmp_path, {"my presets/mine.json": "hours of work"})
    elsewhere = everything(tmp_path / "my presets")
    link = game / SERVER / "Presets"
    link.symlink_to(tmp_path / "my presets")
    before = everything(game)

    services.disable_mod(game, "CoolMod")
    assert not cool_folders(game)
    assert everything(tmp_path / "my presets") == elsewhere
    services.enable_mod(game, "CoolMod")

    assert link.is_symlink()
    assert not changes_between(before, everything(game))
    assert everything(tmp_path / "my presets") == elsewhere


# --- removing and installing again --------------------------------------------


@pytest.fixture(params=["archive", "forge", "local-source"])
def install(
    request: pytest.FixtureRequest, game: Path, shelf: ForgeShelf, tmp_path: Path, local_source_store: Path
) -> Install:
    """Install CoolMod 1.0.0 on request, on each of the ways the player has."""
    archive = mod_archive(tmp_path / "cool", "CoolMod", "1.0.0", release())
    if request.param == "archive":
        return lambda: services.install_from_archive(game, archive)
    if request.param == "local-source":
        folder = tmp_path / "project"
        folder.mkdir()
        files = {path: str(content) for path, content in release().items()}
        write_build(folder, "CoolMod.zip", files=files)
        services.add_local_source(game, folder, store_path=local_source_store)
        return lambda: services.install_local_source(game, folder, "CoolMod", store_path=local_source_store)
    link = "https://dl.example/CoolMod-1.0.0.zip"
    echo_dependencies(shelf.router, [])
    client = seed_target(
        lambda: shelf.client,
        shelf.router,
        shelf.db_path,
        mod_id=201,
        name="CoolMod",
        version="1.0.0",
        version_id=2010,
        link=link,
        content_length=mock_download(shelf.router, link, archive),
    )
    return lambda: services.install_mod(game, "CoolMod", "1.0.0", db_path=shelf.db_path, client=client)


@pytest.mark.parametrize("take_out", [_disable, _remove, _remove_and_clean], ids=["disabled", "removed", "cleaned"])
def test_installing_again_brings_every_file_back(game: Path, install: Install, take_out: TakeOut) -> None:
    """Take the mod out and install it once more; the folder is the one before.

    Reinstalling is what players do to repair a mod, whether they turned it off
    or removed it first, and their presets must survive that.
    """
    install()
    write_players_files(game)
    before = everything(game)

    take_out(game)
    assert not cool_folders(game)
    assert_nothing_blocks(game)
    install()

    assert not changes_between(before, everything(game))
    assert mod_states(game)["CoolMod"] == ("1.0.0", "installed")
    assert_nothing_blocks(game)


@pytest.mark.parametrize(
    ("shipped", "expected"),
    [
        pytest.param("default preset", {PRESET: "default preset", f"{PRESET}.kept": "mine"}, id="other-content"),
        pytest.param("mine", {PRESET: "mine"}, id="same-content"),
    ],
)
def test_a_release_that_ships_a_file_of_that_name_does_not_replace_the_players(
    game: Path, make_archive: MakeArchive, tmp_path: Path, shipped: str, expected: dict[str, str]
) -> None:
    """Install a newer release with a preset where the player had one; both are there afterwards.

    The release needs its own file in place, so the one of the player comes
    back next to it, unless both are the same.
    """
    services.install_from_archive(game, mod_archive(tmp_path / "cool", "CoolMod", "1.0.0", release()))
    write_files(game, {PRESET: "mine"})
    services.remove_mod(game, "CoolMod")

    services.install_from_archive(game, make_archive({**whole_release("2.0.0"), PRESET: shipped}, "zip"))

    presets = {f"{SERVER}/Presets/{file.name}": file.read_text("utf-8") for file in (game / PRESET).parent.iterdir()}
    assert presets == expected
    assert_nothing_blocks(game)
    before = everything(game)
    services.disable_mod(game, "CoolMod")
    assert not cool_folders(game)
    services.enable_mod(game, "CoolMod")
    assert not changes_between(before, everything(game))


# --- histories of older versions ----------------------------------------------


def _taken_out_by_an_older_version(root: Path) -> None:
    """Disable CoolMod like a version that deleted the player's files for good."""
    for path in write_players_files(root):
        (root / path).unlink()
    legacy_take_out(root, "CoolMod", "disabled")


@pytest.mark.parametrize("rounds", [0, 1], ids=["never-kept", "kept-before"])
def test_a_mod_an_older_version_disabled_is_enabled_without_extra_files(
    game: Path, shelf: ForgeShelf, rounds: int
) -> None:
    """An older version recorded nothing about the player's files, so just the mod returns.

    Files kept by an earlier disabling are outdated by then: they came back
    with the mod, and whatever happened to them later was the older version's.
    Guards behaviour that held before files were kept.
    """
    shelf.install(game, "CoolMod", "1.0.0", release())
    active = everything(game)
    for _ in range(rounds):
        write_files(game, {PRESET: "an early preset"})
        services.disable_mod(game, "CoolMod")
        services.enable_mod(game, "CoolMod")
        assert (game / PRESET).is_file()
        (game / PRESET).unlink()
        (game / PRESET).parent.rmdir()
    _taken_out_by_an_older_version(game)

    services.enable_mod(game, "CoolMod")

    cool = {path: entry for path, entry in everything(game).items() if "CoolMod" in path and entry[0] != "folder"}
    assert cool == {path: entry for path, entry in active.items() if path in whole_release()}
    assert mod_states(game)["CoolMod"] == ("1.0.0", "enabled")
    assert_nothing_blocks(game)


# --- what is recorded ---------------------------------------------------------


@pytest.mark.parametrize(("operation", "state"), [("disable", "disabled"), ("remove", "removed")])
def test_the_history_holds_the_files_and_names_them(played: Path, operation: str, state: str) -> None:
    """Keeping takes a step of its own in front of the one that takes the mod out, which names the files.

    Both are the on-disk format another version or the port reads, and the
    content has to be in the history, because it is nowhere else by then.
    """
    write_files(played, {CLIENT_PRESET: b"\x00\r\nhours of work\n"})
    before = services.history(played)

    through_services(played, operation, "CoolMod")

    taken_out, kept, *earlier = services.history(played)
    assert [commit.hash for commit in earlier] == [commit.hash for commit in before]
    assert kept.subject == "snapshot: files kept of CoolMod"
    assert taken_out.subject == f"mod: CoolMod {state}"
    named: list[str] = json.loads(taken_out.trailers["Mod-Kept-Files"])
    assert CLIENT_PRESET in named
    assert in_layout(played, PRESET) in named
    assert git(played, "cat-file", "-s", f"{kept.hash}:{CLIENT_PRESET}").strip() == "17"


# --- the state at setup -------------------------------------------------------


@pytest.mark.parametrize(
    "operations",
    [("disable",), ("remove",), ("disable", "enable"), ("disable", "enable", "disable")],
    ids="-".join,
)
def test_the_return_to_setup_still_reaches_the_state_at_setup(tmp_path: Path, operations: tuple[str, ...]) -> None:
    """Files kept or brought back since the setup do not survive the return to it.

    The folder is as it was on that day, and a second return has nothing left
    to do. Guards behaviour that held before files were kept.
    """
    root = build_game(tmp_path)
    before = everything(root)
    set_up(root, adopt=True)
    write_files(root, {f"{GOOD}/Presets/my preset.json": "later", f"{GOOD}/cache.bin": b"\x00later"})
    for operation in operations:
        through_services(root, operation, "Good")

    return_to_setup(root)

    assert not changed_by_setup(before, root)
    steps = len(services.history(root))
    assert return_to_setup(root)
    assert len(services.history(root)) == steps
