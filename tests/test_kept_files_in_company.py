"""Files nobody recorded, when their folder is not the mod's alone any more.

Another mod moves into the folder, a file of the same name turns up, the folder
is not used any longer, the next local build has other folders, or a file
cannot be read. Whatever happens, no file of the player is deleted for good or
replaced, no file is left where it blocks the next operation, and what cannot
be put back is named.
"""

import json
import os
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from conftest import clean_repo_at
from game_sequences import PLUGINS, Files, git, mod_states, through_services, write_files
from introduction import is_plain
from localsource_builds import write_build
from modded_installations import changes_between, everything
from players_files import (
    CLIENT,
    CLIENT_PRESET,
    PRESET,
    SERVER,
    assert_nothing_blocks,
    cool_folders,
    install_files,
    release,
    steps_taken,
    texts_in,
    write_players_files,
)
from sptmod.core import services
from sptmod.core.errors import ModFileWriteError

pytestmark = pytest.mark.timeout(60)

ADDON = f"{SERVER}/addon/addon.js"

type Operation = Callable[[Path], object]
type Rebuild = Callable[[str, Files], None]


@pytest.fixture
def game(fake_game_dir: Path) -> Path:
    """A game folder in which CoolMod and the unrelated mod Neighbour are installed."""
    clean_repo_at(fake_game_dir)
    install_files(fake_game_dir, "Neighbour", {f"{PLUGINS}/Neighbour/neighbour.dll": "MZ"})
    install_files(fake_game_dir, "CoolMod", release())
    return fake_game_dir


# --- another mod in the folder ------------------------------------------------


@pytest.mark.parametrize("back", [("CoolMod", "Addon"), ("Addon", "CoolMod")], ids="-first-then-".join)
def test_files_of_a_shared_folder_leave_with_the_last_mod_and_come_back(game: Path, back: tuple[str, str]) -> None:
    """Two mods share a folder; its unrecorded files leave with the second one and return.

    Nobody can tell which of the two wrote a file. As long as one is active
    the files stay where they are, with both off nothing is left to load, and
    the first one that is back, whichever it is, brings them back.
    """
    install_files(game, "Addon", {ADDON: "addon"})
    write_files(game, {PRESET: "hours of work"})
    before = everything(game)

    services.disable_mod(game, "CoolMod")
    assert (game / PRESET).read_text("utf-8") == "hours of work"
    services.disable_mod(game, "Addon")
    assert not cool_folders(game)
    assert_nothing_blocks(game)
    for name in back:
        services.enable_mod(game, name)
        assert texts_in(game, f"{SERVER}/Presets") == {"my preset.json": "hours of work"}
        assert_nothing_blocks(game)

    assert not changes_between(before, everything(game))


def test_files_come_back_into_a_folder_another_mod_uses_by_now(game: Path) -> None:
    """A mod installed into the folder while CoolMod was off keeps its files, and so does the player."""
    write_players_files(game)
    before = everything(game)
    services.disable_mod(game, "CoolMod")
    install_files(game, "Addon", {ADDON: "addon"})

    services.enable_mod(game, "CoolMod")

    assert (game / ADDON).read_text("utf-8") == "addon"
    after = everything(game)
    assert not changes_between(before, {path: entry for path, entry in after.items() if path in before})
    assert_nothing_blocks(game)


# --- something else at the path -----------------------------------------------


@pytest.mark.parametrize(
    ("there", "expected"),
    [
        pytest.param(
            {"my preset.json": "of Addon"},
            {"my preset.json": "of Addon", "my preset.json.kept": "mine"},
            id="other-content",
        ),
        pytest.param({"my preset.json": "mine"}, {"my preset.json": "mine"}, id="same-content"),
        pytest.param(
            {"my preset.json": "of Addon", "my preset.json.kept": "kept once"},
            {"my preset.json": "of Addon", "my preset.json.kept": "kept once", "my preset.json.kept2": "mine"},
            id="second-name-taken-too",
        ),
    ],
)
def test_a_file_in_the_place_stays_and_the_kept_one_comes_back_next_to_it(
    game: Path, there: dict[str, str], expected: dict[str, str]
) -> None:
    """Another mod put a file where the player's preset was; enabling keeps both.

    Replacing it would break the other mod, dropping the preset would lose it,
    and a copy of the very same content would only be clutter.
    """
    presets = f"{SERVER}/Presets"
    write_files(game, {PRESET: "mine"})
    services.disable_mod(game, "CoolMod")
    install_files(game, "Addon", {f"{presets}/{name}": content for name, content in there.items()})

    services.enable_mod(game, "CoolMod")

    assert texts_in(game, presets) == expected
    assert_nothing_blocks(game)
    services.disable_mod(game, "Addon")
    services.enable_mod(game, "Addon")
    assert texts_in(game, presets) == expected


def test_a_file_in_the_place_of_the_folder_does_not_stop_the_mod(game: Path) -> None:
    """Another mod has a file where the folder of the player's preset was; enabling still works.

    Nothing of the other mod is touched, and no later operation is blocked by
    what could not be put back.
    """
    write_files(game, {PRESET: "mine"})
    services.disable_mod(game, "CoolMod")
    install_files(game, "Addon", {f"{SERVER}/Presets": "a file of Addon"})

    services.enable_mod(game, "CoolMod")

    assert mod_states(game)["CoolMod"] == ("1.0.0", "enabled")
    assert (game / SERVER / "Presets").read_text("utf-8") == "a file of Addon"
    assert_nothing_blocks(game)


# --- a folder nobody uses any more --------------------------------------------


def test_files_of_a_folder_the_mod_does_not_use_any_more_stay_kept_and_are_named(game: Path) -> None:
    """The player deleted the only file the mod had in one of its folders; enabling leaves that folder out.

    A preset put back into it would look like a mod copied in by hand and block
    everything. The result names it, and the preset of the other folder is back.
    """
    write_files(game, {PRESET: "mine", CLIENT_PRESET: "of the plugin"})
    (game / CLIENT / "cool.dll").unlink()
    services.disable_mod(game, "CoolMod")
    assert not cool_folders(game)

    result = services.enable_mod(game, "CoolMod")

    assert cool_folders(game) == [SERVER]
    assert (game / PRESET).read_text("utf-8") == "mine"
    assert_nothing_blocks(game)
    assert result.kept_files == [Path(CLIENT_PRESET)]


@pytest.mark.parametrize("operation", ["disable", "remove"])
def test_a_release_without_a_folder_does_not_get_the_files_of_it(game: Path, operation: str) -> None:
    """Install a release that has no plugin any more; only the files of the remaining folder return."""
    write_files(game, {PRESET: "mine", CLIENT_PRESET: "of the plugin"})
    through_services(game, operation, "CoolMod")

    install_files(game, "CoolMod", {f"{SERVER}/mod.js": "server only"}, version="2.0.0")

    assert cool_folders(game) == [SERVER]
    assert (game / PRESET).read_text("utf-8") == "mine"
    assert_nothing_blocks(game)


# --- the next local build -----------------------------------------------------


@pytest.fixture
def rebuild(game: Path, tmp_path: Path, local_source_store: Path) -> Rebuild:
    """Build CoolMod in a project folder and install that build over the one before.

    The archive installed by ``game`` goes first, because it came from elsewhere.
    """
    folder = tmp_path / "project"
    folder.mkdir()
    services.add_local_source(game, folder, store_path=local_source_store)
    services.remove_mod(game, "CoolMod")

    def install(version: str, files: Files) -> None:
        archive = write_build(
            folder, "CoolMod.zip", version=version, files={path: str(content) for path, content in files.items()}
        )
        assert archive.is_file()
        services.install_local_source(game, folder, "CoolMod", store_path=local_source_store)

    install("1.0.0", release())
    return install


def test_the_next_local_build_keeps_the_files_of_the_folders_it_uses(game: Path, rebuild: Rebuild) -> None:
    """Rebuilding a mod is an update to its author, so nothing next to its files changes.

    Were the files deleted with the old build, an author would lose the
    presets with every single rebuild.
    """
    write_players_files(game)
    before = everything(game)

    rebuild("1.0.1", release("1.0.1"))

    after = everything(game)
    changed = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
    assert changed == {f"{SERVER}/package.json", *release()}
    assert mod_states(game)["CoolMod"] == ("1.0.1", "installed")
    assert_nothing_blocks(game)


def test_files_of_a_folder_the_next_local_build_gives_up_are_kept(game: Path, rebuild: Rebuild) -> None:
    """The new build has no plugin, so the folder of it goes and its preset is kept in the history.

    The step taking the old build out names the file, the step before holds
    its content. The preset in the folder the new build uses has not moved.
    """
    write_files(game, {PRESET: "mine", CLIENT_PRESET: "of the plugin"})
    earlier = steps_taken(game)

    rebuild("1.0.1", {f"{SERVER}/mod.js": "server only"})

    assert cool_folders(game) == [SERVER]
    assert (game / PRESET).read_text("utf-8") == "mine"
    assert_nothing_blocks(game)
    steps = [commit for commit in services.history(game) if commit.hash not in earlier]
    (kept,) = (commit for commit in steps if commit.subject == "snapshot: files kept of CoolMod")
    assert git(game, "show", f"{kept.hash}:{CLIENT_PRESET}") == "of the plugin"
    (taken_out,) = (commit for commit in steps if commit.subject == "mod: CoolMod removed")
    assert json.loads(taken_out.trailers["Mod-Kept-Files"]) == [CLIENT_PRESET]


def test_files_come_back_when_a_later_local_build_uses_their_folder_again(game: Path, rebuild: Rebuild) -> None:
    """Build the plugin into its folder, then into another one, then into the first one again.

    An author who tries another folder name and goes back must find the preset
    of the first build; the build in between did not use its folder.
    """
    write_files(game, {CLIENT_PRESET: "hours of work"})
    before = everything(game)

    rebuild("1.0.1", {f"{SERVER}/mod.js": "code of 1.0.0", f"{PLUGINS}/me.cool/cool.dll": "MZ 1.0.0"})
    assert cool_folders(game) == [SERVER]
    assert_nothing_blocks(game)
    rebuild("1.0.0", release())

    assert not changes_between(before, everything(game))
    assert_nothing_blocks(game)


def test_a_local_build_that_ships_a_file_of_the_player_puts_it_next_to_its_own(game: Path, rebuild: Rebuild) -> None:
    """The new build brings a preset of the same name; the player's is there at once under another name.

    The build needs its own file in place, and the player sees right away that
    nothing got lost. The preset then goes and comes back with the mod like
    every other one, once, and a removal leaves none of it for the game to load.
    """
    write_files(game, {PRESET: "mine"})
    both = {"my preset.json": "of the build", "my preset.json.kept": "mine"}

    rebuild("1.0.1", {**release("1.0.1"), PRESET: "of the build"})
    assert texts_in(game, f"{SERVER}/Presets") == both
    assert_nothing_blocks(game)

    for _ in range(2):
        services.disable_mod(game, "CoolMod")
        assert not cool_folders(game)
        services.enable_mod(game, "CoolMod")
        assert texts_in(game, f"{SERVER}/Presets") == both
    removed = services.remove_mod(game, "CoolMod")
    assert removed.kept_files == [Path(f"{PRESET}.kept")]
    assert not cool_folders(game)
    assert_nothing_blocks(game)
    install_files(game, "CoolMod", release())
    assert texts_in(game, f"{SERVER}/Presets") == {"my preset.json.kept": "mine"}


# --- files nobody can read ----------------------------------------------------


def _disable(root: Path) -> object:
    """Take CoolMod out by disabling it."""
    return services.disable_mod(root, "CoolMod")


def _remove(root: Path) -> object:
    """Take CoolMod out by removing it."""
    return services.remove_mod(root, "CoolMod")


def _apply_set_without(root: Path) -> object:
    """Take CoolMod out by applying the stored mod set that does not name it."""
    return services.apply_mod_set(root, "Without", store_path=root.parent / "sets.json")


@pytest.mark.parametrize("closed", [f"{SERVER}/Presets/secret.json", f"{SERVER}/Presets"], ids=["file", "folder"])
@pytest.mark.parametrize(
    "take_out",
    [
        pytest.param(_disable, id="disable"),
        pytest.param(_remove, id="remove"),
        pytest.param(_apply_set_without, id="mod-set"),
    ],
)
def test_a_file_that_cannot_be_kept_keeps_the_mod_in_place(game: Path, take_out: Operation, closed: str) -> None:
    """Taking the mod out is refused while a file next to it cannot be read, and changes nothing.

    Its content could not be brought back. The message names it in words a
    player understands; once it can be read, the same operation works and the
    file comes back with the mod.
    """
    store = game.parent / "sets.json"
    entry = services.ModSetEntry(forge_id="", name="Neighbour", version="1.0.0", enabled=True)
    services.save_mod_set(game, "Without", entries=[entry], store_path=store)
    write_files(game, {f"{SERVER}/Presets/secret.json": "hours of work", CLIENT_PRESET: "of the plugin"})
    permissions = (game / closed).stat().st_mode
    readable = everything(game)
    (game / closed).chmod(0)
    before, history = everything(game), steps_taken(game)

    try:
        with pytest.raises(ModFileWriteError, match=re.escape(closed)) as refusal:
            take_out(game)
        assert is_plain(str(refusal.value))
        assert not changes_between(before, everything(game))
        assert steps_taken(game) == history
        assert mod_states(game)["CoolMod"] == ("1.0.0", "installed")
    finally:
        if (game / closed).exists():
            (game / closed).chmod(permissions)

    take_out(game)
    assert not cool_folders(game)
    install_files(game, "CoolMod", release())
    assert not changes_between(readable, everything(game))


def test_a_file_that_cannot_be_read_does_not_stop_the_next_local_build(game: Path, rebuild: Rebuild) -> None:
    """Nothing has to be kept in a folder the new build uses, so the file just stays there."""
    secret = game / SERVER / "Presets/secret.json"
    write_files(game, {f"{SERVER}/Presets/secret.json": "hours of work"})
    secret.chmod(0)

    rebuild("1.0.1", release("1.0.1"))

    assert mod_states(game)["CoolMod"] == ("1.0.1", "installed")
    assert os.path.lexists(secret)
    secret.chmod(0o644)
    assert secret.read_text("utf-8") == "hours of work"
