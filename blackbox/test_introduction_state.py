"""Getting back to the state sptmod found when it was introduced.

A player who tries sptmod on an installation they already play on has to be
able to undo everything done since: take new mods out again and switch the
old ones back on. The files then have to be the very same ones.
"""

import json
from pathlib import Path

import pytest

from blackbox.archives import ModBuild, client_mod, combined_mod, server_mod
from blackbox.conftest import Connect
from blackbox.driver import Sptmod
from blackbox.forge import FakeForge
from blackbox.game import DEFAULT_PROFILE_ID, build_game, profile_document
from blackbox.json_values import as_list, as_object, as_text
from blackbox.layouts import SPT_40, SPT_41, SPT_50, Layout

_OLD_SERVER = server_mod("Realism", "2.1.0", files={"notes.txt": b"one\r\ntwo\n"})
_OLD_CLIENT = client_mod("Looter", "3.0.0")


@pytest.fixture(
    params=[
        pytest.param(SPT_40, id="spt-4.0"),
        pytest.param(SPT_41, id="spt-4.1"),
        pytest.param(SPT_50, id="spt-5.0"),
    ]
)
def introduced(request: pytest.FixtureRequest, tmp_path: Path, connect: Connect) -> Sptmod:
    """Introduce sptmod on a game with two mods, an edited config and a profile using them."""
    layout: Layout = request.param
    game = build_game(tmp_path / "game", layout)
    game.place(_OLD_SERVER, _OLD_CLIENT)
    game.mod_file(_OLD_SERVER.server("config/config.json")).write_bytes(b'{"enabled": false}\r\n')
    game.mod_file(_OLD_SERVER.server("notes.txt")).chmod(0o755)
    game.write_profile(profile_document("Nikita", extra_items=["68a1f0c2d4e5b6a7c8d9aaaa"]))
    sptmod = connect(game)
    sptmod.arrange_rpc("init_game_dir")
    sptmod.arrange_rpc("adopt_mod", target=f"{layout.mods}/Realism")
    sptmod.arrange_rpc("adopt_mod", target="BepInEx/plugins/Looter", version_override="3.0.0")
    return sptmod


def _publish_new_mod(forge: FakeForge, sptmod: Sptmod) -> ModBuild:
    """Publish a mod with two versions, install the first and return that build."""
    mod = combined_mod("BigMap", server_files={"big.json": json.dumps([1, 2]).encode()})
    listing = forge.publish_mod("BigMap")
    forge.publish_version(listing, "1.0.0", mod.archive())
    sptmod.arrange_rpc("sync_catalog")
    sptmod.arrange_rpc("install_mod", mod_id_or_name="BigMap")
    update = mod.evolve("1.1.0", write={mod.server("big.json"): b"[3]", mod.client("extra.dll"): b"x"})
    forge.publish_version(listing, "1.1.0", update.archive())
    return mod


def test_taking_back_installs_and_toggles_restores_the_introduction_state(
    introduced: Sptmod, forge: FakeForge
) -> None:
    """Install a new mod, disable both old ones, then undo each of these steps.

    Every file of the introduction is back with the same bytes and executable
    bits, profile and edited config included.
    """
    at_introduction = introduced.game.tree()
    layout = introduced.game.layout
    mod = _publish_new_mod(forge, introduced)
    for name in ("Realism", "Looter"):
        introduced.arrange_rpc("disable_mod", name=name)
    old_files = [*_OLD_SERVER.installed(layout), *_OLD_CLIENT.installed(layout)]
    introduced.check(
        at_introduction.without(old_files).with_files(mod.installed(layout)),
        [("Realism", "2.1.0", "disabled"), ("Looter", "3.0.0", "disabled"), ("BigMap", "1.0.0", "installed")],
    )

    assert introduced.rpc("remove_mod", name="BigMap").succeeded
    for name in ("Looter", "Realism"):
        assert introduced.rpc("enable_mod", name=name).succeeded

    introduced.check(
        at_introduction,
        [("Realism", "2.1.0", "enabled"), ("Looter", "3.0.0", "enabled"), ("BigMap", "1.0.0", "removed")],
    )


def test_taking_back_an_updated_mod_restores_the_introduction_state(introduced: Sptmod, forge: FakeForge) -> None:
    """Install a new mod, update it and remove it again.

    Updating in between must make no difference: the files are those of the
    introduction.
    """
    at_introduction = introduced.game.tree()
    _publish_new_mod(forge, introduced)
    introduced.arrange_rpc("update_mod", name="BigMap")

    assert introduced.rpc("remove_mod", name="BigMap").succeeded

    introduced.check(
        at_introduction,
        [("Realism", "2.1.0", "installed"), ("Looter", "3.0.0", "installed"), ("BigMap", "1.1.0", "removed")],
    )


def test_going_back_to_setup_restores_the_introduction_state(introduced: Sptmod, forge: FakeForge) -> None:
    """Install one mod, remove an old one, disable the other and play, then go back to the setup in one go.

    Mods, settings and profile are as they were then. Only the profile that
    changed is copied to the game's backups first.
    """
    game = introduced.game
    at_introduction = game.tree()
    _publish_new_mod(forge, introduced)
    introduced.arrange_rpc("remove_mod", name="Realism")
    introduced.arrange_rpc("disable_mod", name="Looter")
    game.write({"BepInEx/config/BepInEx.cfg": b"[Caching]\n"})
    game.write_profile(profile_document("Leveled"))
    leveled = game.path(f"{game.layout.profiles}/{DEFAULT_PROFILE_ID}.json").read_bytes()

    result = introduced.rpc("restore_setup")

    assert result.succeeded, result.describe()
    backups = [as_text(path) for path in as_list(as_object(result.data)["backups"])]
    introduced.check(
        at_introduction.with_files(dict.fromkeys(backups, leveled)),
        [("Realism", "2.1.0", "installed"), ("Looter", "3.0.0", "installed"), ("BigMap", "1.0.0", "removed")],
    )
    assert len(backups) == 1
