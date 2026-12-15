"""A mod's own settings file through disabling, enabling, removing and updating.

Mods rewrite the settings they ship while the game runs, and players edit them
by hand. sptmod secures such a change by itself before the next operation; from
then on the edit is the player's and has to survive everything short of removing
the mod, while the mod stays fully manageable without force. Program files are
the opposite case: they always take the new release.

The cases of an unedited settings file already held before edits were told from
what a mod shipped; they guard against keeping too much.
"""

import json
from pathlib import Path

import pytest
import respx

from conftest import clean_repo_at
from fixture_types import ClientFactory
from game_sequences import (
    MODS,
    PLUGINS,
    ForgeShelf,
    Surface,
    capture,
    files_below,
    managed_files,
    mod_states,
    package_json,
    through_cli,
    through_rpc,
    through_services,
    write_files,
)
from sptmod.core import services

CONFIG = f"{MODS}/CoolMod/config/config.json"
CODE = f"{MODS}/CoolMod/src/mod.js"
PACKAGE = f"{MODS}/CoolMod/package.json"
EDITED = '{"difficulty": "hard",\r\n "by": "the player"}'
SETTINGS_SUFFIXES = ("json", "jsonc", "json5", "cfg", "ini", "toml", "yaml", "yml", "xml", "txt", "conf")


def _release(version: str, default: str = "default of 1.0.0") -> dict[str, str | bytes]:
    """Return what the release ``version`` ships, with ``default`` as its settings."""
    return {CODE: f"code of {version}", CONFIG: default, f"{PLUGINS}/CoolMod/cool.dll": f"MZ {version}"}


@pytest.fixture
def shelf(
    respx_router: respx.MockRouter, client_factory: ClientFactory, db_path: Path, tmp_path: Path
) -> ForgeShelf:
    """A Forge that recommends whatever release a test published last."""
    return ForgeShelf(respx_router, client_factory(), db_path, tmp_path / "releases")


@pytest.fixture
def game(fake_game_dir: Path, shelf: ForgeShelf) -> Path:
    """A game folder with the first release of CoolMod, its settings unchanged."""
    clean_repo_at(fake_game_dir)
    shelf.install(fake_game_dir, "CoolMod", "1.0.0", _release("1.0.0"))
    return fake_game_dir


def _edit(root: Path, content: str = EDITED) -> None:
    """Change the settings of CoolMod and have sptmod secure the change.

    A snapshot records it exactly as any operation does before it starts.
    """
    write_files(root, {CONFIG: content})
    services.snapshot(root)


def _settings(root: Path) -> str:
    """Return the settings CoolMod finds in the game folder."""
    return (root / CONFIG).read_bytes().decode()


@pytest.mark.parametrize("surface", [through_services, through_rpc, through_cli], ids=["service", "rpc", "cli"])
def test_edited_settings_survive_disabling_and_enabling(game: Path, surface: Surface) -> None:
    """Nothing of the mod stays while it is disabled, and the edit returns with it.

    The edit is a later change to a file of the mod, which must not count as
    somebody else's claim to that file. Two rounds, because the first enabling
    must not turn the edit into something the second one loses.
    """
    _edit(game)
    active = managed_files(game)

    for _ in range(2):
        surface(game, "disable", "CoolMod")
        assert files_below(game, "CoolMod") == set()
        surface(game, "enable", "CoolMod")
        assert managed_files(game) == active

    assert mod_states(game) == {"CoolMod": ("1.0.0", "enabled")}


@pytest.mark.parametrize("surface", [through_services, through_rpc, through_cli], ids=["service", "rpc", "cli"])
def test_a_mod_with_edited_settings_can_be_removed(game: Path, surface: Surface) -> None:
    """Removing needs no force and leaves neither the edit nor any other file."""
    _edit(game)

    surface(game, "remove", "CoolMod")

    assert files_below(game, "CoolMod") == set()
    assert not capture(game).unrecorded
    assert mod_states(game) == {"CoolMod": ("1.0.0", "removed")}


def test_settings_edited_right_before_an_operation_survive_it(game: Path) -> None:
    """An edit nobody secured yet is secured by the operation itself and returns.

    This is the everyday case: the game was just closed, and disabling the mod
    is the first thing the player does.
    """
    write_files(game, {CONFIG: EDITED})

    services.disable_mod(game, "CoolMod")
    assert files_below(game, "CoolMod") == set()
    services.enable_mod(game, "CoolMod")

    assert _settings(game) == EDITED


@pytest.mark.parametrize(
    "defaults",
    [
        ["default of 1.0.0"],
        ["default of 2.0.0"],
        ["default of 1.0.0", "default of 1.0.0"],
        ["default of 1.0.0", "default of 3.0.0"],
        ["default of 2.0.0", "default of 3.0.0"],
    ],
    ids=["same-default", "new-default", "same-twice", "new-in-the-second", "new-in-both"],
)
def test_edited_settings_survive_updates_without_force(
    game: Path, shelf: ForgeShelf, defaults: list[str]
) -> None:
    """After each update the settings are the player's and the program is new.

    ``defaults`` is what the settings of the following releases look like. Two
    updates in a row show that keeping the edit once does not make it pass for
    the default of that release.
    """
    _edit(game)

    for number, default in enumerate(defaults, start=2):
        version = f"{number}.0.0"
        shelf.upgrade(game, "CoolMod", version, _release(version, default))
        assert _settings(game) == EDITED
        assert (game / CODE).read_text(encoding="utf-8") == f"code of {version}"
        assert (game / PACKAGE).read_text(encoding="utf-8") == package_json("CoolMod", version)

    after = capture(game)
    assert not after.unrecorded
    assert after.mods == {"CoolMod": (f"{len(defaults) + 1}.0.0", "updated")}


def test_an_update_says_when_a_new_default_was_not_taken(game: Path, shelf: ForgeShelf) -> None:
    """The result names the settings file whose new default the player misses.

    Keeping the edit silently would leave the player wondering why a new
    option does nothing.
    """
    _edit(game)

    result = shelf.upgrade(game, "CoolMod", "2.0.0", _release("2.0.0", "default of 2.0.0"))

    assert [(warning.severity, warning.path) for warning in result.warnings] == [("warning", Path(CONFIG))]


def test_unedited_settings_take_every_new_default(game: Path, shelf: ForgeShelf) -> None:
    """Without an edit the settings follow each release, and nothing is warned about.

    Disabling and enabling in between must not make the file look edited.
    """
    second = shelf.upgrade(game, "CoolMod", "2.0.0", _release("2.0.0", "default of 2.0.0"))
    assert _settings(game) == "default of 2.0.0"
    services.disable_mod(game, "CoolMod")
    services.enable_mod(game, "CoolMod")

    third = shelf.upgrade(game, "CoolMod", "3.0.0", _release("3.0.0", "default of 3.0.0"))

    assert _settings(game) == "default of 3.0.0"
    assert second.warnings == []
    assert third.warnings == []


def test_settings_edited_before_a_pause_survive_the_update_after_it(game: Path, shelf: ForgeShelf) -> None:
    """Edit, disable, enable, update, disable, enable: the edit is there at the end.

    Enabling writes the edited file as if the mod brought it along; the update
    still has to know what the mod really shipped.
    """
    _edit(game)
    services.disable_mod(game, "CoolMod")
    services.enable_mod(game, "CoolMod")

    shelf.upgrade(game, "CoolMod", "2.0.0", _release("2.0.0", "default of 2.0.0"))
    assert _settings(game) == EDITED
    assert (game / CODE).read_text(encoding="utf-8") == "code of 2.0.0"

    services.disable_mod(game, "CoolMod")
    assert files_below(game, "CoolMod") == set()
    services.enable_mod(game, "CoolMod")
    assert _settings(game) == EDITED


def test_settings_first_edited_after_an_update_survive_the_next(game: Path, shelf: ForgeShelf) -> None:
    """The default to compare with is the one of the release that shipped last."""
    shelf.upgrade(game, "CoolMod", "2.0.0", _release("2.0.0", "default of 2.0.0"))
    _edit(game)

    shelf.upgrade(game, "CoolMod", "3.0.0", _release("3.0.0", "default of 3.0.0"))

    assert _settings(game) == EDITED


def test_every_kind_of_settings_file_is_kept_and_no_program_file(game: Path, shelf: ForgeShelf) -> None:
    """All settings formats keep their edit; code, libraries and package.json do not.

    A changed program file kept across an update would pair old code with a new
    release, and a kept ``package.json`` would misname the version.
    """
    settings = {f"{MODS}/CoolMod/config/options.{suffix}": "default" for suffix in SETTINGS_SUFFIXES}
    program = {f"{PLUGINS}/CoolMod/cool.dll": "MZ", f"{MODS}/CoolMod/src/mod.js": "code"}
    shelf.upgrade(game, "CoolMod", "2.0.0", {**settings, **program})
    write_files(game, dict.fromkeys([*settings, *program], EDITED))
    write_files(game, {PACKAGE: json.dumps({"name": "CoolMod", "version": "2.0.0", "edited": True})})
    services.snapshot(game)

    newer = {path: f"{content} of 3.0.0" for path, content in {**settings, **program}.items()}
    shelf.upgrade(game, "CoolMod", "3.0.0", newer)

    found = {path: (game / path).read_bytes().decode() for path in newer}
    assert found == {**newer, **dict.fromkeys(settings, EDITED)}
    assert (game / PACKAGE).read_text(encoding="utf-8") == package_json("CoolMod", "3.0.0")
