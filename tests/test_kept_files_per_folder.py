"""Files kept from the folder of a mod belong to that folder, whichever mod uses it next.

A release moves to another folder and back, two mods share one, a fork has
another name: each time somebody other than the mod the files were kept for
brings their folder back first. The files return with the folder, exactly once,
and never into the place of another file, not even one whose name differs only
in casing.
"""

import json
from pathlib import Path

import pytest

from conftest import clean_repo_at
from game_sequences import PLUGINS, mod_archive, mod_states, through_services, write_files
from introduced_game import GOOD, build_game
from introduction import return_to_setup, set_up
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
    texts_in,
    whole_release,
)
from sptmod.core import services

pytestmark = pytest.mark.timeout(60)

PRESETS = f"{SERVER}/Presets"
ADDON = f"{SERVER}/addon/addon.js"
MOVED = {f"{SERVER}/mod.js": "code of 2.0.0", f"{PLUGINS}/me.cool/cool.dll": "MZ 2.0.0"}


@pytest.fixture
def game(fake_game_dir: Path) -> Path:
    """A game folder in which CoolMod and the unrelated mod Neighbour are installed."""
    clean_repo_at(fake_game_dir)
    install_files(fake_game_dir, "Neighbour", {f"{PLUGINS}/Neighbour/neighbour.dll": "MZ"})
    install_files(fake_game_dir, "CoolMod", release())
    return fake_game_dir


@pytest.fixture
def shared(game: Path) -> Path:
    """The same folder with Addon, which lives in the server folder of CoolMod, and two presets.

    One preset is in the folder the two mods share, the other one in the
    folder that is CoolMod's alone.
    """
    install_files(game, "Addon", {ADDON: "addon"})
    write_files(game, {PRESET: "shared", CLIENT_PRESET: "of the plugin"})
    return game


# --- a release in another folder in between -----------------------------------


@pytest.mark.parametrize("operation", ["disable", "remove"])
def test_files_come_back_when_an_older_release_returns_to_their_folder(game: Path, operation: str) -> None:
    """Try a release that moved to another folder, then go back; the folder is the one before.

    The newer release neither used the old folder nor took the preset along,
    so taking it out again must not make sptmod forget the preset.
    """
    write_files(game, {PRESET: "mine", CLIENT_PRESET: "of the plugin"})
    before = everything(game)
    through_services(game, operation, "CoolMod")
    install_files(game, "CoolMod", MOVED, version="2.0.0")
    assert cool_folders(game) == [SERVER]
    through_services(game, operation, "CoolMod")
    assert_nothing_blocks(game)

    install_files(game, "CoolMod", release())

    assert not changes_between(before, everything(game))
    assert_nothing_blocks(game)


@pytest.mark.parametrize("name", ["coolmod", "A Fork"], ids=["other-casing", "other-name"])
def test_files_come_back_with_a_mod_of_another_name_in_their_folder(game: Path, tmp_path: Path, name: str) -> None:
    """Remove a mod and install a fork that uses the same folders under a name of its own.

    The presets lie in the folder the fork reads, so the fork gets them, as it
    would have without a mod manager.
    """
    write_files(game, {PRESET: "mine", CLIENT_PRESET: "of the plugin"})
    before = everything(game)
    services.remove_mod(game, "CoolMod")

    archive = mod_archive(tmp_path / "fork", "CoolMod", "1.0.0", release())
    services.install_from_archive(game, archive, name_override=name)

    assert mod_states(game)[name] == ("1.0.0", "installed")
    assert not changes_between(before, everything(game))
    assert_nothing_blocks(game)


# --- two mods in one folder ---------------------------------------------------


def _assert_files_follow_their_folders(root: Path) -> None:
    """Expect each preset exactly while a mod that uses its folder is active, and only once."""
    active = {mod.name for mod in services.list_mods(root)}
    in_use = {PRESETS: active & {"CoolMod", "Addon"}, f"{CLIENT}/presets": active & {"CoolMod"}}
    expected = {PRESETS: {"my preset.json": "shared"}, f"{CLIENT}/presets": {"mine.json": "of the plugin"}}
    for folder, users in in_use.items():
        found = texts_in(root, folder) if (root / folder).is_dir() else {}
        assert found == (expected[folder] if users else {}), (folder, active)
    if not in_use[PRESETS]:
        assert not cool_folders(root)


@pytest.mark.parametrize(
    "order",
    [
        ("disable CoolMod", "disable Addon", "enable CoolMod", "enable Addon"),
        ("disable Addon", "disable CoolMod", "enable Addon", "enable CoolMod"),
        ("disable CoolMod", "remove Addon", "enable CoolMod"),
        ("disable Addon", "remove CoolMod", "enable Addon"),
        ("disable CoolMod", "disable Addon", "enable CoolMod", "disable CoolMod", "enable Addon", "enable CoolMod"),
        ("disable Addon", "disable CoolMod", "enable Addon", "disable Addon", "enable CoolMod", "disable CoolMod"),
    ],
    ids=", ".join,
)
def test_files_follow_their_folder_in_whatever_order_mods_are_turned_off_and_on(
    shared: Path, order: tuple[str, ...]
) -> None:
    """After every single step, a preset is there exactly while a mod uses its folder.

    Which of the two mods went last decides nothing. Were the files tied to
    that one, the other would come back without them, and for good when the
    last one was removed.
    """
    for step in order:
        operation, name = step.split()
        through_services(shared, operation, name)
        _assert_files_follow_their_folders(shared)
        assert_nothing_blocks(shared)


@pytest.mark.parametrize(
    "order",
    [("None", "CoolMod", "Addon", "CoolMod"), ("Addon", "CoolMod", "None", "Addon", "Both"), ("CoolMod", "Addon")],
    ids=", ".join,
)
def test_files_follow_their_folder_through_mod_sets(shared: Path, mod_set_store: Path, order: tuple[str, ...]) -> None:
    """Switch between sets that have none, one or both of the two mods; the presets follow.

    A change from one mod to the other empties the folder and fills it again
    within one switch of the set.
    """
    line_ups = {"None": (), "CoolMod": ("CoolMod",), "Addon": ("Addon",), "Both": ("CoolMod", "Addon")}
    for name, mods in line_ups.items():
        entries = [
            services.ModSetEntry(forge_id="", name=mod, version="1.0.0", enabled=True) for mod in (*mods, "Neighbour")
        ]
        services.save_mod_set(shared, name, entries=entries, store_path=mod_set_store)

    for name in order:
        services.apply_mod_set(shared, name, store_path=mod_set_store)
        active = {mod.name for mod in services.list_mods(shared)}
        assert active == {"Neighbour", *line_ups[name]}
        _assert_files_follow_their_folders(shared)


# --- names that differ in casing ----------------------------------------------


def test_a_shipped_file_whose_name_differs_only_in_casing_counts_as_in_the_way(game: Path) -> None:
    """The player had ``Config.json``, the new release ships ``config.json``; the player's returns renamed.

    On Windows the two are one file, so writing it back under its own name
    would replace the one of the mod. The rule is the same everywhere.
    """
    write_files(game, {f"{SERVER}/settings/Config.json": "mine"})
    services.remove_mod(game, "CoolMod")

    install_files(game, "CoolMod", {**release("2.0.0"), f"{SERVER}/settings/config.json": "default"}, version="2.0.0")

    expected = {"config.json": "default", "Config.json.kept": "mine"}
    assert texts_in(game, f"{SERVER}/settings") == expected
    assert_nothing_blocks(game)
    services.disable_mod(game, "CoolMod")
    assert not cool_folders(game)
    services.enable_mod(game, "CoolMod")
    assert texts_in(game, f"{SERVER}/settings") == expected


def test_files_move_along_when_the_next_release_spells_the_folder_differently(game: Path) -> None:
    """A preset kept from ``Sain`` comes back into ``SAIN``, the folder the next release has.

    On Windows the two are one folder. Put back under the old spelling
    elsewhere, the preset would lie in a folder no mod uses, where the game
    does not find it and every later operation is refused.
    """
    old, new = f"{PLUGINS}/Sain", f"{PLUGINS}/SAIN"
    install_files(game, "Sain", {f"{old}/sain.dll": "MZ 1.0.0"})
    write_files(game, {f"{old}/Presets/mine.json": "hours of work"})
    services.remove_mod(game, "Sain")

    install_files(game, "Sain", {f"{new}/sain.dll": "MZ 2.0.0"}, version="2.0.0")

    assert [folder.name for folder in (game / PLUGINS).iterdir() if folder.name.lower() == "sain"] == ["SAIN"]
    assert texts_in(game, f"{new}/Presets") == {"mine.json": "hours of work"}
    assert_nothing_blocks(game)
    before = everything(game)
    services.disable_mod(game, "Sain")
    assert not (game / new).exists()
    services.enable_mod(game, "Sain")
    assert not changes_between(before, everything(game))


# --- once and no more ---------------------------------------------------------


def test_a_file_that_came_back_and_was_deleted_does_not_return_with_another_mod(shared: Path) -> None:
    """Both mods went and came back, then the player deletes the preset; it stays deleted.

    Every later operation in the folder looks at what is still kept, and a
    file that has returned is not kept any more.
    """
    for operation in ("disable", "enable"):
        for name in ("CoolMod", "Addon"):
            through_services(shared, operation, name)
    assert (shared / PRESET).is_file()
    (shared / PRESET).unlink()
    (shared / PRESETS).rmdir()

    services.disable_mod(shared, "Addon")
    services.enable_mod(shared, "Addon")
    install_files(shared, "Second", {f"{SERVER}/second/second.js": "second"})
    services.disable_mod(shared, "CoolMod")
    services.enable_mod(shared, "CoolMod")

    assert not (shared / PRESETS).exists()
    assert (shared / CLIENT_PRESET).read_text("utf-8") == "of the plugin"


def test_a_file_that_came_back_under_another_name_does_not_return_again(game: Path) -> None:
    """A release ships the preset's name, then an older one does not; there is still one preset.

    The original name is free again after the second change. The file was put
    back once already, so it keeps the name it got.
    """
    write_files(game, {PRESET: "mine"})
    services.remove_mod(game, "CoolMod")
    install_files(game, "CoolMod", {**release("2.0.0"), PRESET: "default"}, version="2.0.0")
    assert texts_in(game, PRESETS) == {"my preset.json": "default", "my preset.json.kept": "mine"}
    services.remove_mod(game, "CoolMod")

    install_files(game, "CoolMod", release())

    assert texts_in(game, PRESETS) == {"my preset.json.kept": "mine"}


def test_the_step_that_brings_files_back_names_them_by_their_first_name(game: Path) -> None:
    """The history says which kept files have returned, also where one had to take another name.

    This is the on-disk format that tells later operations, and other
    versions, what is still kept; a wrong name in it returns a file twice.
    """
    write_files(game, {PRESET: "mine", f"{PRESETS}/second.json": "also mine", CLIENT_PRESET: "of the plugin"})
    services.remove_mod(game, "CoolMod")

    install_files(
        game, "CoolMod", {f"{SERVER}/mod.js": "server only", PRESET: "default"}, version="2.0.0"
    )

    newest = services.history(game)[0]
    assert newest.subject == "mod: CoolMod 2.0.0"
    returned: list[str] = json.loads(newest.trailers["Mod-Returned-Files"])
    assert sorted(returned) == [PRESET, f"{PRESETS}/second.json"]


# --- two versions of one file -------------------------------------------------


def test_a_second_preset_written_after_an_adoption_does_not_replace_the_first(game: Path) -> None:
    """Remove a mod, copy it in by hand and adopt it, let the game write the preset anew, reinstall.

    Adopting takes a folder as it is and brings nothing back, so two versions
    of the preset are kept by the end. Both return: the newest at its place,
    as the player had it last, and the older one next to it.
    """
    write_files(game, {PRESET: "hours of work"})
    services.remove_mod(game, "CoolMod")
    write_files(game, {path: content for path, content in whole_release().items() if path.startswith(SERVER)})
    services.adopt_mod(game, Path(SERVER))
    assert not (game / PRESET).exists()
    write_files(game, {PRESET: "default of the game"})
    services.remove_mod(game, "CoolMod")

    install_files(game, "CoolMod", release())

    assert texts_in(game, PRESETS) == {
        "my preset.json": "default of the game",
        "my preset.json.kept": "hours of work",
    }
    assert_nothing_blocks(game)


def test_a_second_preset_written_after_a_return_to_setup_does_not_replace_the_first(tmp_path: Path) -> None:
    """Disable a mod, return to the setup, let the game write the preset anew, remove and reinstall.

    The return brings the mod back without the preset kept since, so here as
    well two versions are kept by the end, and both return.
    """
    root = build_game(tmp_path)
    set_up(root, adopt=True)
    preset = f"{GOOD}/Presets/mine.json"
    write_files(root, {preset: "hours of work"})
    services.disable_mod(root, "Good")
    return_to_setup(root)
    write_files(root, {preset: "default of the game"})
    services.remove_mod(root, "Good")

    install_files(root, "Good", {f"{GOOD}/mod.js": "code"})

    assert texts_in(root, f"{GOOD}/Presets") == {
        "mine.json": "default of the game",
        "mine.json.kept": "hours of work",
    }
    services.disable_mod(root, "Plugin")
    assert mod_states(root)["Plugin"][1] == "disabled"


# --- a folder nobody asked about ----------------------------------------------


def test_enabling_one_of_two_disabled_mods_brings_back_only_its_files(game: Path) -> None:
    """Two mods with presets in folders of their own are off; each gets its presets when it is enabled.

    A preset put back for the mod that is still off would lie in a folder no
    mod uses, and every later operation would be refused because of it.
    """
    other = f"{PLUGINS}/Other"
    install_files(game, "Other", {f"{other}/other.dll": "MZ"})
    write_files(game, {PRESET: "mine", CLIENT_PRESET: "of the plugin", f"{other}/mine.json": "of Other"})
    before = everything(game)
    services.disable_mod(game, "CoolMod")
    services.disable_mod(game, "Other")

    services.enable_mod(game, "CoolMod")

    assert texts_in(game, PRESETS) == {"my preset.json": "mine"}
    assert texts_in(game, f"{CLIENT}/presets") == {"mine.json": "of the plugin"}
    assert not (game / other).exists()
    assert_nothing_blocks(game)
    services.enable_mod(game, "Other")
    assert not changes_between(before, everything(game))


def test_files_do_not_return_into_the_folder_of_a_mod_that_was_not_touched(tmp_path: Path) -> None:
    """Keep a preset, return to the setup, then change other mods; the first mod stays as it was at setup.

    The return brings the mod back without the preset, which is what the
    player asked for. Enabling or installing some other mod is no reason to
    put files into its folder.
    """
    root = build_game(tmp_path)
    set_up(root, adopt=True)
    write_files(root, {f"{GOOD}/Presets/my preset.json": "later than the setup"})
    services.disable_mod(root, "Good")
    return_to_setup(root)
    at_setup = everything(root / GOOD)
    assert at_setup

    services.disable_mod(root, "Plugin")
    services.enable_mod(root, "Plugin")
    assert not changes_between(at_setup, everything(root / GOOD))
    install_files(root, "Newcomer", {f"{PLUGINS}/Newcomer/newcomer.dll": "MZ"})

    assert not changes_between(at_setup, everything(root / GOOD))
    assert mod_states(root)["Newcomer"] == ("1.0.0", "installed")
