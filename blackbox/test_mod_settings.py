"""Files that change while the player plays, across every mod operation.

Mods rewrite their own shipped config, the player edits configs below
``BepInEx/config``, and mods write files of their own while the game runs.
"""

from dataclasses import dataclass

import pytest

from blackbox.archives import ModBuild, combined_mod, server_mod
from blackbox.forge import FakeForge
from blackbox.forge_catalog import PublishedMod
from blackbox.json_values import Json
from blackbox.known_bugs import known_bug
from blackbox.layouts import CONFIG_ROOT
from blackbox.operations import Operations
from blackbox.snapshot import Tree

_PLAYER_CONFIG = f"{CONFIG_ROOT}/com.bigmap.cfg"
_BYSTANDER = ("Bystander", "1.0.0", "installed")


@dataclass(frozen=True)
class Played:
    """A game that was played with two mods installed from the Forge.

    Attributes:
        operations: The operations on the game.
        forge: The fake Forge.
        listing: The mod on the Forge.
        mod: The installed version of the mod.
        bare: The game folder with only the bystander installed.
    """

    operations: Operations
    forge: FakeForge
    listing: PublishedMod
    mod: ModBuild
    bare: Tree

    def installed(self, path: str) -> str:
        """Return where the file of an archive path lies in this game."""
        return self.operations.sptmod.game.layout.installed_path(path)

    def write(self, path: str, content: bytes) -> None:
        """Write a game-relative file the way the game or the player does."""
        self.operations.sptmod.game.write({path: content})

    def tree(self) -> Tree:
        """Return the current files."""
        return self.operations.sptmod.game.tree()

    def check(self, tree: Tree, version: str, state: str, pending: dict[str, Json] | None = None) -> None:
        """Assert the complete state, the bystander unchanged."""
        self.operations.sptmod.check(tree, [_BYSTANDER, ("BigMap", version, state)], pending)


@pytest.fixture
def played(managed: Operations, forge: FakeForge) -> Played:
    """Install a bystander and a combined mod that ships a config, both from the Forge."""
    bystander, mod = server_mod("Bystander"), combined_mod("BigMap")
    listing = forge.publish_mod("BigMap")
    forge.publish_version(listing, "1.0.0", mod.archive())
    forge.publish_version(forge.publish_mod("Bystander"), "1.0.0", bystander.archive())
    sptmod = managed.sptmod
    sptmod.arrange_rpc("sync_catalog")
    managed.install_from_forge("Bystander").arranged()
    bare = sptmod.game.tree()
    managed.install_from_forge("BigMap").arranged()
    return Played(managed, forge, listing, mod, bare)


_EDITED = b'{\n  "enabled": false,\n  "multiplier": 7\n}\n'


@known_bug("lsm", "disabling is refused as a conflict with the mod's own config")
def test_a_mod_that_rewrote_its_config_keeps_it_across_disable_and_enable(played: Played) -> None:
    """Let the mod rewrite its shipped config, then disable and enable it.

    Disabling takes all its files away without being forced, and enabling
    brings the config back as it was last, not as it was shipped.
    """
    played.write(played.installed(played.mod.server("config/config.json")), _EDITED)
    edited = played.tree()

    played.operations.disable("BigMap").expect_success()
    played.check(played.bare, "1.0.0", "disabled")
    played.operations.enable("BigMap").expect_success()
    played.check(edited, "1.0.0", "enabled")


@known_bug("lsm", "removing is refused as a conflict with the mod's own config")
def test_a_mod_that_rewrote_its_config_can_be_removed(played: Played) -> None:
    """Let the mod rewrite its shipped config, then remove it: nothing of it stays."""
    played.write(played.installed(played.mod.server("config/config.json")), _EDITED)

    played.operations.remove("BigMap").expect_success()

    played.check(played.bare, "1.0.0", "removed")


@pytest.mark.parametrize(
    "new_default",
    [
        pytest.param(None, id="shipped-config-unchanged"),
        pytest.param(b'{\n  "enabled": true,\n  "multiplier": 2\n}\n', id="shipped-config-changed-too"),
    ],
)
@known_bug("lsm", "the update is refused because of the mod's own config")
def test_an_update_keeps_the_config_the_mod_rewrote(played: Played, new_default: bytes | None) -> None:
    """Let the mod rewrite its shipped config, then update it without force.

    The code of the new version arrives and the settings stay as the player
    has them, whether or not the author changed the defaults.
    """
    config = played.mod.server("config/config.json")
    played.write(played.installed(config), _EDITED)
    written = {played.mod.server("new.json"): b"new"}
    update = played.mod.evolve("1.1.0", write=written if new_default is None else {**written, config: new_default})
    played.forge.publish_version(played.listing, "1.1.0", update.archive())

    played.operations.update("BigMap").expect_success()

    layout = played.operations.sptmod.game.layout
    expected = played.bare.with_files({**update.installed(layout), played.installed(config): _EDITED})
    played.check(expected, "1.1.0", "updated")


def test_a_rewritten_config_is_reported_and_kept_by_operations_on_other_mods(played: Played) -> None:
    """Let the mod rewrite its shipped config, then disable the other mod.

    The change is named as a setting of the mod, it blocks nothing, and it is
    secured on the way instead of being lost.
    """
    config = played.installed(played.mod.server("config/config.json"))
    played.write(config, _EDITED)
    edited = played.tree()
    played.check(edited, "1.0.0", "installed", {"modified_mod_settings": [config]})

    played.operations.disable("Bystander").expect_success()

    layout = played.operations.sptmod.game.layout
    played.operations.sptmod.check(
        edited.without(server_mod("Bystander").installed(layout)),
        [("Bystander", "1.0.0", "disabled"), ("BigMap", "1.0.0", "installed")],
    )


def test_player_configs_survive_every_operation(played: Played) -> None:
    """Edit a config below ``BepInEx/config`` before every operation on its mod.

    Those files belong to the player: updating, disabling, enabling and
    removing the mod leave the latest edit in place byte for byte.
    """
    update = played.mod.evolve("1.1.0", write={played.mod.server("new.json"): b"new"})
    layout = played.operations.sptmod.game.layout

    played.write(_PLAYER_CONFIG, b"[General]\r\nRange = 1\r\n")
    edited = played.bare.with_files({_PLAYER_CONFIG: b"[General]\r\nRange = 1\r\n"})
    played.check(
        edited.with_files(played.mod.installed(layout)), "1.0.0", "installed", {"modified_configs": [_PLAYER_CONFIG]}
    )
    played.operations.disable("BigMap").expect_success()
    played.check(edited, "1.0.0", "disabled")

    played.write(_PLAYER_CONFIG, b"[General]\r\nRange = 2\r\n")
    edited = played.bare.with_files({_PLAYER_CONFIG: b"[General]\r\nRange = 2\r\n"})
    played.operations.enable("BigMap").expect_success()
    played.check(edited.with_files(played.mod.installed(layout)), "1.0.0", "enabled")

    played.forge.publish_version(played.listing, "1.1.0", update.archive())
    played.write(_PLAYER_CONFIG, b"[General]\r\nRange = 3\r\n")
    edited = played.bare.with_files({_PLAYER_CONFIG: b"[General]\r\nRange = 3\r\n"})
    played.operations.update("BigMap").expect_success()
    played.check(edited.with_files(update.installed(layout)), "1.1.0", "updated")


def test_a_player_config_survives_removing_the_mod(played: Played) -> None:
    """Edit the config of a mod, then remove the mod.

    The player may install it again later, so the settings stay.
    """
    played.write(_PLAYER_CONFIG, b"[General]\nRange = 9\n")

    played.operations.remove("BigMap").expect_success()

    played.check(played.bare.with_files({_PLAYER_CONFIG: b"[General]\nRange = 9\n"}), "1.0.0", "removed")


def test_files_a_mod_writes_while_playing_go_with_the_mod(played: Played) -> None:
    """Let both mods write files of their own, then update, disable and enable one.

    Such files are nobody's manual install, so nothing is pending. An update
    keeps them, disabling takes them away so the folder is not loaded as a
    broken mod, and the other mod keeps its own all along.
    """
    cache = {played.installed(played.mod.server("cache/state.json")): b"{}"}
    cache[played.installed(played.mod.client("log.txt"))] = b"log"
    foreign = {played.installed("SPT/user/mods/Bystander/cache/own.json"): b"{}"}
    for path, content in {**cache, **foreign}.items():
        played.write(path, content)
    layout = played.operations.sptmod.game.layout
    bare = played.bare.with_files(foreign)
    played.check(bare.with_files({**played.mod.installed(layout), **cache}), "1.0.0", "installed")

    played.operations.disable("BigMap").expect_success()
    played.check(bare, "1.0.0", "disabled")
    played.operations.enable("BigMap").expect_success()
    played.check(bare.with_files(played.mod.installed(layout)), "1.0.0", "enabled")

    for path, content in cache.items():
        played.write(path, content)
    update = played.mod.evolve("1.1.0", write={played.mod.server("new.json"): b"new"})
    played.forge.publish_version(played.listing, "1.1.0", update.archive())
    played.operations.update("BigMap").expect_success()
    played.check(bare.with_files({**update.installed(layout), **cache}), "1.1.0", "updated")


def test_files_a_mod_wrote_while_playing_are_removed_with_it(played: Played) -> None:
    """Let a mod write files of its own, then remove it: no folder of it is left to load."""
    played.write(played.installed(played.mod.server("cache/state.json")), b"{}")

    played.operations.remove("BigMap").expect_success()

    played.check(played.bare, "1.0.0", "removed")
