"""What a player is told about the files nobody recorded in the folder of a mod.

The files vanish from the folder when a mod goes, so every transport has to say
that they are kept and when they come back: the service results, the answers of
``sptmod rpc`` the app reads, and the text of the command line. Applying a mod
set turns mods off and on as well and reports the same.
"""

import contextlib
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from conftest import clean_repo_at
from fixture_types import JsonDict
from game_sequences import PLUGINS, mod_archive, write_files
from introduction import call, is_plain
from modded_installations import changes_between, everything
from players_files import (
    CLIENT,
    CLIENT_PRESET,
    assert_nothing_blocks,
    cool_folders,
    install_files,
    release,
    write_players_files,
)
from sptmod.cli import app
from sptmod.core import services

pytestmark = pytest.mark.timeout(60)


@pytest.fixture(params=["fake_game_dir", "fake_game_dir_runtime"], ids=["SPT", "SPT_Runtime"])
def game(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    """A game folder, once per layout, in which CoolMod and the unrelated mod Neighbour are installed."""
    root: Path = request.getfixturevalue(str(request.param))
    clean_repo_at(root)
    for name, files in (("Neighbour", {f"{PLUGINS}/Neighbour/neighbour.dll": "MZ"}), ("CoolMod", release())):
        services.install_from_archive(root, mod_archive(tmp_path / "archives", name, "1.0.0", files))
    return root


def _run(root: Path, *command: str) -> str:
    """Run a command in the game folder and return its output without line breaks."""
    with contextlib.chdir(root):
        result = CliRunner().invoke(app, list(command))
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())


# --- service results and rpc --------------------------------------------------


def test_the_results_name_the_files_that_were_kept(game: Path) -> None:
    """Disabling and removing name every file they took along, enabling has none left to name."""
    files = write_players_files(game)

    disabled = services.disable_mod(game, "CoolMod")
    enabled = services.enable_mod(game, "CoolMod")
    removed = services.remove_mod(game, "CoolMod")

    assert sorted(disabled.kept_files) == files
    assert not enabled.kept_files
    assert sorted(removed.kept_files) == files


def test_a_shared_folder_leaves_nothing_to_report(game: Path, tmp_path: Path) -> None:
    """A file that stays in the folder of another active mod was not kept, so it is not named."""
    addon = mod_archive(tmp_path / "archives", "Addon", "1.0.0", {f"{CLIENT}/addon.dll": "MZ"})
    services.install_from_archive(game, addon)
    write_files(game, {CLIENT_PRESET: "hours of work"})

    result = services.disable_mod(game, "CoolMod")

    assert not result.kept_files
    assert (game / CLIENT_PRESET).is_file()


def test_the_app_is_told_about_the_files(game: Path) -> None:
    """The answers of all three calls carry the paths as text, an empty list when there are none."""
    files = [path.as_posix() for path in write_players_files(game)]
    request: JsonDict = {"path": str(game), "name": "CoolMod"}

    assert sorted(call("disable_mod", request)["kept_files"]) == files
    assert call("enable_mod", request)["kept_files"] == []
    assert sorted(call("remove_mod", request)["kept_files"]) == files


# --- mod sets -----------------------------------------------------------------


@pytest.fixture
def sets(game: Path, mod_set_store: Path) -> Path:
    """A store with the sets ``Both``, and ``Without``, which turns CoolMod off."""
    services.save_mod_set(game, "Both", store_path=mod_set_store)
    entry = services.ModSetEntry(forge_id="", name="Neighbour", version="1.0.0", enabled=True)
    services.save_mod_set(game, "Without", entries=[entry], store_path=mod_set_store)
    return mod_set_store


def test_switching_between_mod_sets_brings_every_file_back(game: Path, sets: Path) -> None:
    """Play with the set that has the mod off and go back; the folder is the one before.

    Players switch sets for a single evening, without any thought of losing
    what the mods of the other set have stored.
    """
    write_players_files(game)
    before = everything(game)

    for _ in range(2):
        services.apply_mod_set(game, "Without", store_path=sets)
        assert not cool_folders(game)
        assert_nothing_blocks(game)
        services.apply_mod_set(game, "Both", store_path=sets)
        assert not changes_between(before, everything(game))


def test_applying_a_mod_set_names_the_files(game: Path, sets: Path) -> None:
    """The set that turns the mod off names its files, for the service and the app alike."""
    files = write_players_files(game)

    off = services.apply_mod_set(game, "Without", store_path=sets)
    on = services.apply_mod_set(game, "Both", store_path=sets)
    answer = call("apply_mod_set", {"path": str(game), "name": "Without", "store_path": str(sets)})

    assert sorted(off.kept_files) == files
    assert not on.kept_files
    assert sorted(answer["kept_files"]) == [path.as_posix() for path in files]


@pytest.mark.parametrize("is_shared", [False, True], ids=["folder-unused", "folder-used-by-the-next-mod"])
def test_applying_a_mod_set_names_what_stays_kept(game: Path, mod_set_store: Path, is_shared: bool) -> None:
    """The set turns a mod on that has lost the folder of its preset; a notice names the preset.

    Where the set turns on another mod after it that uses the folder, the
    preset is back by the end, and a notice would send the player searching.
    """
    names = ["CoolMod", "Addon"] if is_shared else ["CoolMod"]
    if is_shared:
        install_files(game, "Addon", {f"{CLIENT}/addon.dll": "MZ"})
    entries = [services.ModSetEntry(forge_id="", name=name, version="1.0.0", enabled=True) for name in names]
    services.save_mod_set(game, "Evening", entries=entries, store_path=mod_set_store)
    write_files(game, {CLIENT_PRESET: "of the plugin"})
    (game / CLIENT / "cool.dll").unlink()
    for name in reversed(names):
        services.disable_mod(game, name)

    result = services.apply_mod_set(game, "Evening", store_path=mod_set_store)

    assert result.enabled == names
    assert (game / CLIENT_PRESET).is_file() is is_shared
    assert [CLIENT_PRESET in notice for notice in result.notices] == ([] if is_shared else [True])
    assert all(is_plain(notice) and "still kept" in notice for notice in result.notices)


# --- the command line ---------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "way_back"),
    [(("disable", "CoolMod"), "enable"), (("remove", "CoolMod", "--yes"), "install")],
    ids=["disable", "remove"],
)
def test_the_command_line_says_what_is_kept_and_how_it_comes_back(
    game: Path, command: tuple[str, ...], way_back: str
) -> None:
    """The output counts and names the files and says which command brings them back."""
    write_files(game, {CLIENT_PRESET: "one", f"{CLIENT}/cache.bin": b"\x00"})

    output = _run(game, *command)

    assert re.search(r"\b2 files\b", output)
    assert CLIENT_PRESET in output
    assert f"{CLIENT}/cache.bin" in output
    assert re.search(rf"\bkept\b.*\b{way_back}\b", output)
    assert is_plain(output)


def test_the_command_line_names_no_more_than_five_files(game: Path) -> None:
    """A cache of hundreds of files must not bury the message; the count still says how many."""
    names = [f"cache-{number}.bin" for number in range(7)]
    write_files(game, {f"{CLIENT}/cache/{name}": name for name in names})

    output = _run(game, "disable", "CoolMod")

    assert re.search(r"\b7 files\b", output)
    assert len([name for name in names if name in output]) == 5


def test_the_command_line_names_what_enabling_could_not_put_back(game: Path) -> None:
    """The folder of the preset is not used any more, so it is still kept, and the output says so."""
    write_files(game, {CLIENT_PRESET: "of the plugin"})
    (game / CLIENT / "cool.dll").unlink()
    _run(game, "disable", "CoolMod")

    output = _run(game, "enable", "CoolMod")

    assert re.search(r"\bkept\b", output)
    assert CLIENT_PRESET in output


def test_the_command_line_stays_silent_without_such_files(game: Path) -> None:
    """Nothing was kept, so a message about kept files would only raise questions."""
    for command in (("disable", "CoolMod"), ("enable", "CoolMod"), ("remove", "CoolMod", "--yes")):
        assert "kept" not in _run(game, *command)
