"""Archives that ship files below ``BepInEx/config``.

That folder holds the player's settings, so sptmod never writes into it. An
author who packs a configuration expects it to arrive, though, and the mod may
not work as described without it. The player therefore has to be told, with
the names of the files, while everything else is installed as usual.
"""

from pathlib import Path

import pytest
import respx
from typer.testing import CliRunner

from conftest import clean_repo_at
from fixture_types import ClientFactory, MakeArchive
from game_sequences import (
    MODS,
    PLUGINS,
    Files,
    ForgeShelf,
    capture,
    managed_files,
    mod_archive,
    package_json,
    write_files,
)
from sptmod.cli import app
from sptmod.core import services
from sptmod.core.models import Conflict

PLUGIN: Files = {f"{PLUGINS}/CoolMod/cool.dll": "MZ"}
CONFIGS: Files = {
    "BepInEx/config/com.acme.cool.cfg": "default of the author",
    "BepInEx/config/cool/presets.json": "presets of the author",
}
PLAYERS = "BepInEx/config/com.acme.cool.cfg"


@pytest.fixture
def shelf(
    respx_router: respx.MockRouter, client_factory: ClientFactory, db_path: Path, tmp_path: Path
) -> ForgeShelf:
    """A Forge that recommends whatever release a test published last."""
    return ForgeShelf(respx_router, client_factory(), db_path, tmp_path / "releases")


@pytest.fixture
def game(fake_game_dir: Path) -> Path:
    """A game folder nothing is installed in."""
    clean_repo_at(fake_game_dir)
    return fake_game_dir


def _configs(root: Path) -> dict[str, bytes]:
    """Return the files in the folder of the player's settings."""
    return {path: entry[0] for path, entry in managed_files(root).items() if path.startswith("BepInEx/config/")}


def _assert_names_the_configs(warnings: list[Conflict]) -> None:
    """Assert that exactly one warning names every configuration file of the archive."""
    (warning,) = warnings
    assert warning.severity == "warning"
    assert [path for path in CONFIGS if path not in warning.message] == []


@pytest.mark.parametrize("edited", [None, b"the player's\r\nown"], ids=["no-config-yet", "player-has-one"])
@pytest.mark.parametrize("prefix", ["", "CoolMod 1.0.0/"], ids=["plain", "in-a-wrapper-folder"])
def test_an_install_names_the_configs_it_leaves_out(
    game: Path, make_archive: MakeArchive, prefix: str, edited: bytes | None
) -> None:
    """The mod is installed, no configuration is written, and one warning says so.

    A configuration the player already has stays byte for byte, and removing
    the mod leaves it alone as well.
    """
    if edited is not None:
        write_files(game, {PLAYERS: edited})
    before = _configs(game)
    members = {f"{MODS}/CoolMod/package.json": package_json("CoolMod", "1.0.0"), **PLUGIN, **CONFIGS}
    archive = make_archive({f"{prefix}{path}": content for path, content in members.items()}, "zip")

    result = services.install_from_archive(game, archive)

    _assert_names_the_configs(result.warnings)
    assert result.files == [Path(f"{MODS}/CoolMod/package.json"), *map(Path, PLUGIN)]
    assert _configs(game) == before
    assert not capture(game).unrecorded
    services.remove_mod(game, "CoolMod")
    assert _configs(game) == before


def test_an_update_names_the_configs_it_leaves_out(game: Path, shelf: ForgeShelf) -> None:
    """A release that starts to ship configurations updates everything else.

    The player has set the plugin up in the meantime; that file stays byte for
    byte, and the other configuration does not appear.
    """
    shelf.install(game, "CoolMod", "1.0.0", PLUGIN)
    write_files(game, {PLAYERS: b"the player's\r\nown"})

    result = shelf.upgrade(game, "CoolMod", "2.0.0", {f"{PLUGINS}/CoolMod/cool.dll": "MZ 2", **CONFIGS})

    _assert_names_the_configs(result.warnings)
    assert (game / PLUGINS / "CoolMod/cool.dll").read_bytes() == b"MZ 2"
    assert _configs(game) == {PLAYERS: b"the player's\r\nown"}
    assert not capture(game).unrecorded


def test_an_archive_without_configs_warns_about_nothing(game: Path, shelf: ForgeShelf) -> None:
    """Neither the install nor the update speaks of configurations there are none of.

    A settings file inside the mod's own folder is no such file and is written.
    """
    own = f"{MODS}/CoolMod/config/config.json"
    archive = mod_archive(shelf.archives, "Plain", "1.0.0", {f"{PLUGINS}/Plain/plain.dll": "MZ"})
    shelf.install(game, "CoolMod", "1.0.0", PLUGIN)

    installed = services.install_from_archive(game, archive)
    updated = shelf.upgrade(game, "CoolMod", "2.0.0", {**PLUGIN, own: "default"})

    assert not installed.warnings
    assert not updated.warnings
    assert (game / own).read_bytes() == b"default"


@pytest.mark.parametrize("command", ["install", "update"])
def test_the_commands_print_the_warning(
    game: Path, shelf: ForgeShelf, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """Someone working in a terminal reads the names of the files, too."""
    monkeypatch.chdir(game)
    arguments = ["update", "CoolMod", "--yes"]
    if command == "install":
        archive = mod_archive(shelf.archives, "CoolMod", "1.0.0", {**PLUGIN, **CONFIGS})
        arguments = ["install", "--file", str(archive)]
    else:
        shelf.install(game, "CoolMod", "1.0.0", PLUGIN)
        shelf.publish("CoolMod", "2.0.0", {**PLUGIN, **CONFIGS})

    result = CliRunner().invoke(app, arguments)

    assert result.exit_code == 0
    printed = "".join(result.output.split())
    assert "warning:" in printed
    assert [path for path in CONFIGS if path not in printed] == []
