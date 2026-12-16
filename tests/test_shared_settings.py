"""One settings file that two mods ship, edited by the player.

Mods of one family often come with the same configuration file, and the second
one is forced over the first. The player edits that one file. Whichever mod
leaves or is updated afterwards, the edit is the player's work and stays for
the mod that is still there.
"""

from pathlib import Path

import pytest
import respx

from conftest import clean_repo_at
from fixture_types import ClientFactory
from game_sequences import (
    MODS,
    Files,
    ForgeShelf,
    capture,
    files_below,
    managed_files,
    mod_states,
    package_json,
    through_services,
    write_files,
)
from sptmod.core import services

SHARED = f"{MODS}/Shared/config.json"
EDITED = '{"by": "the player"}'
COOL = f"{MODS}/Cool/mod.js"
DEP = f"{MODS}/Dep/mod.js"


@pytest.fixture
def shelf(
    respx_router: respx.MockRouter, client_factory: ClientFactory, db_path: Path, tmp_path: Path
) -> ForgeShelf:
    """A Forge that recommends whatever release a test published last."""
    return ForgeShelf(respx_router, client_factory(), db_path, tmp_path / "releases")


def _text(root: Path) -> dict[str, str]:
    """Return the files of both mods in the game folder."""
    return {
        path: entry[0].decode()
        for path, entry in managed_files(root).items()
        if path.startswith((f"{MODS}/Cool/", f"{MODS}/Dep/", f"{MODS}/Shared/"))
    }


def _files(name: str, version: str) -> Files:
    """Return what the release ``version`` of a mod puts into its own folder."""
    return {f"{MODS}/{name}/package.json": package_json(name, version), f"{MODS}/{name}/mod.js": version}


@pytest.mark.parametrize(("operation", "state"), [("disable", "disabled"), ("remove", "removed")])
def test_the_edit_stays_for_the_mod_below_when_the_one_on_top_leaves(
    fake_game_dir: Path, shelf: ForgeShelf, operation: str, state: str
) -> None:
    """Cool keeps the settings as the player left them after Dep is gone.

    Both came with the same default, so the edit was made for Cool as much as
    for Dep. It then belongs to Cool, and leaves and returns together with it.
    """
    clean_repo_at(fake_game_dir)
    shelf.install(fake_game_dir, "Cool", "1.0.0", {COOL: "1.0.0", SHARED: "default"})
    shelf.install(fake_game_dir, "Dep", "1.0.0", {DEP: "1.0.0", SHARED: "default"}, force=True)
    write_files(fake_game_dir, {SHARED: EDITED})

    through_services(fake_game_dir, operation, "Dep")

    assert _text(fake_game_dir) == {**_files("Cool", "1.0.0"), SHARED: EDITED}
    assert mod_states(fake_game_dir) == {"Cool": ("1.0.0", "installed"), "Dep": ("1.0.0", state)}
    assert not capture(fake_game_dir).unrecorded
    services.disable_mod(fake_game_dir, "Cool")
    assert files_below(fake_game_dir, "Cool", "Dep", "Shared") == set()
    services.enable_mod(fake_game_dir, "Cool")
    assert _text(fake_game_dir) == {**_files("Cool", "1.0.0"), SHARED: EDITED}


@pytest.mark.parametrize("operation", ["disable", "remove"])
@pytest.mark.parametrize("first_out", ["Cool", "Dep"])
def test_an_update_that_catches_up_with_the_mod_on_top_shares_the_edit(
    fake_game_dir: Path, shelf: ForgeShelf, first_out: str, operation: str
) -> None:
    """After the update both mods ship the same default, and either can leave first.

    Cool came with another default before, which Dep covered. That old default
    belongs to a release that is gone, so it never comes back; the one who
    stays keeps the edit, and the last one leaves nothing behind.
    """
    clean_repo_at(fake_game_dir)
    untouched = managed_files(fake_game_dir)
    shelf.install(fake_game_dir, "Cool", "1.0.0", {COOL: "1.0.0", SHARED: "default A"})
    shelf.install(fake_game_dir, "Dep", "1.0.0", {DEP: "1.0.0", SHARED: "default B"}, force=True)
    write_files(fake_game_dir, {SHARED: EDITED})

    shelf.upgrade(fake_game_dir, "Cool", "2.0.0", {COOL: "2.0.0", SHARED: "default B"})

    own = {"Cool": _files("Cool", "2.0.0"), "Dep": _files("Dep", "1.0.0")}
    assert _text(fake_game_dir) == {**own["Cool"], **own["Dep"], SHARED: EDITED}
    (staying,) = own.keys() - {first_out}
    through_services(fake_game_dir, operation, first_out)
    assert _text(fake_game_dir) == {**own[staying], SHARED: EDITED}
    assert not capture(fake_game_dir).unrecorded
    through_services(fake_game_dir, operation, staying)
    assert managed_files(fake_game_dir) == untouched


def test_a_mod_enabled_again_joins_the_settings_edited_meanwhile(fake_game_dir: Path, shelf: ForgeShelf) -> None:
    """Enabling does not stumble over, or reset, an edit made while the mod was away.

    Dep was installed while Cool was disabled and ships the same default. The
    player edited the file for both, so Cool takes it as it is, and it stays
    for either of them.
    """
    clean_repo_at(fake_game_dir)
    shelf.install(fake_game_dir, "Cool", "1.0.0", {COOL: "1.0.0", SHARED: "default"})
    services.disable_mod(fake_game_dir, "Cool")
    shelf.install(fake_game_dir, "Dep", "1.0.0", {DEP: "1.0.0", SHARED: "default"})
    write_files(fake_game_dir, {SHARED: EDITED})

    services.enable_mod(fake_game_dir, "Cool")

    assert _text(fake_game_dir) == {**_files("Cool", "1.0.0"), **_files("Dep", "1.0.0"), SHARED: EDITED}
    assert not capture(fake_game_dir).unrecorded
    services.remove_mod(fake_game_dir, "Dep")
    assert _text(fake_game_dir) == {**_files("Cool", "1.0.0"), SHARED: EDITED}
