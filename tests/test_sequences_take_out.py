"""Install, update, disable, enable and remove as one sequence, on real folders.

An update records only what it changed, so taking out an updated mod has to
take out what every one of its releases left behind and bring back exactly the
release that was active last. Each test runs the whole sequence through public
entry points and compares the complete game folder, together with the mod list
and the recorded history.

Four tests already held before the files of a mod were tracked across its
releases and guard against regressions: the freshly installed mod, taking back a
single step, the ``as-installed`` overlap and the refusal to take out the mod
below. All others describe what was broken.
"""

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
    git,
    legacy_enable,
    legacy_take_out,
    managed_files,
    mod_archive,
    mod_states,
    package_json,
    through_cli,
    through_rpc,
    through_services,
)
from sptmod.core import services
from sptmod.core.errors import ConflictError

# What each release of the mod ships besides its package.json. ``kept.txt`` is
# the same file in every release, ``until-2.txt`` is unchanged in the second
# and dropped by the third.
RELEASES: dict[str, dict[str, str | bytes]] = {
    "1.0.0": {
        f"{MODS}/CoolMod/src/mod.js": "code of 1.0.0",
        f"{MODS}/CoolMod/kept.txt": "never changes",
        f"{MODS}/CoolMod/until-2.txt": "dropped by 3.0.0",
        f"{MODS}/CoolMod/only-1/gone.txt": "dropped by 2.0.0",
        f"{PLUGINS}/CoolMod/cool.dll": b"MZ\x00\r\n 1.0.0",
    },
    "2.0.0": {
        f"{MODS}/CoolMod/src/mod.js": "code of 2.0.0",
        f"{MODS}/CoolMod/kept.txt": "never changes",
        f"{MODS}/CoolMod/until-2.txt": "dropped by 3.0.0",
        f"{MODS}/CoolMod/new-in-2.txt": "added by 2.0.0",
        f"{PLUGINS}/CoolMod/cool.dll": b"MZ\x00\r\n 2.0.0",
    },
    "3.0.0": {
        f"{MODS}/CoolMod/src/mod.js": "code of 3.0.0",
        f"{MODS}/CoolMod/kept.txt": "never changes",
        f"{PLUGINS}/CoolMod/cool.dll": b"MZ\x00\r\n 3.0.0",
    },
}
VERSIONS = list(RELEASES)


@pytest.fixture
def shelf(
    respx_router: respx.MockRouter, client_factory: ClientFactory, db_path: Path, tmp_path: Path
) -> ForgeShelf:
    """A Forge that recommends whatever release a test published last."""
    return ForgeShelf(respx_router, client_factory(), db_path, tmp_path / "releases")


@pytest.fixture
def game(fake_game_dir: Path, shelf: ForgeShelf) -> Path:
    """A game folder in which an unrelated mod, Neighbour, is already installed."""
    clean_repo_at(fake_game_dir)
    shelf.install(
        fake_game_dir,
        "Neighbour",
        "5.0.0",
        {f"{MODS}/Neighbour/mod.js": "neighbour\r\n", f"{PLUGINS}/Neighbour/neighbour.dll": b"MZ\x00\xff"},
    )
    return fake_game_dir


def _bring_to(forge: ForgeShelf, root: Path, version: str) -> None:
    """Install CoolMod and update it release by release until ``version`` is active."""
    forge.install(root, "CoolMod", "1.0.0", RELEASES["1.0.0"])
    for newer in VERSIONS[1 : VERSIONS.index(version) + 1]:
        forge.upgrade(root, "CoolMod", newer, RELEASES[newer])


def _shipped(version: str) -> dict[str, bytes]:
    """Return the files of one CoolMod release as they have to lie in the game folder."""
    files = {f"{MODS}/CoolMod/package.json": package_json("CoolMod", version), **RELEASES[version]}
    return {path: content.encode() if isinstance(content, str) else content for path, content in files.items()}


def _cool_files(root: Path) -> dict[str, bytes]:
    """Return every file of CoolMod that lies in the game folder."""
    return {path: entry[0] for path, entry in managed_files(root).items() if "CoolMod" in path}


@pytest.mark.parametrize("surface", [through_services, through_rpc, through_cli], ids=["service", "rpc", "cli"])
@pytest.mark.parametrize("version", ["2.0.0", "3.0.0"], ids=["one-update", "two-updates"])
@pytest.mark.parametrize(("operation", "state"), [("disable", "disabled"), ("remove", "removed")])
def test_taking_out_an_updated_mod_leaves_nothing_behind(
    game: Path, shelf: ForgeShelf, *, surface: Surface, version: str, operation: str, state: str
) -> None:
    """The folder is byte for byte the one from before the mod was installed.

    Taking back only the last update would return the files of the release
    before it, which the game then loads although the mod is shown as gone.
    """
    untouched = capture(game)
    _bring_to(shelf, game, version)
    steps = len(services.history(game))

    surface(game, operation, "CoolMod")

    after = capture(game)
    assert after.files == untouched.files
    assert after.mods == {"Neighbour": ("5.0.0", "installed"), "CoolMod": (version, state)}
    assert not after.unrecorded
    assert len(after.history) == steps + 1


@pytest.mark.parametrize("operation", ["disable", "remove"])
def test_taking_out_a_freshly_installed_mod_leaves_nothing_behind(
    game: Path, shelf: ForgeShelf, operation: str
) -> None:
    """Without any update the folder returns to the state before the install, too.

    Guards the simplest sequence, which already worked, while ownership of a
    mod's files is worked out differently.
    """
    untouched = managed_files(game)
    _bring_to(shelf, game, "1.0.0")

    through_services(game, operation, "CoolMod")

    assert managed_files(game) == untouched


@pytest.mark.parametrize("surface", [through_services, through_rpc, through_cli], ids=["service", "rpc", "cli"])
@pytest.mark.parametrize("version", ["2.0.0", "3.0.0"], ids=["one-update", "two-updates"])
def test_enabling_brings_back_exactly_the_release_that_was_active_last(
    game: Path, shelf: ForgeShelf, surface: Surface, version: str
) -> None:
    """Disabling and enabling twice ends with the same folder, one step each.

    The second round matters: what the first enabling recorded must describe
    the whole release, or the next disabling leaves files behind.
    """
    _bring_to(shelf, game, version)
    active = capture(game)

    for _ in range(2):
        surface(game, "disable", "CoolMod")
        assert _cool_files(game) == {}
        surface(game, "enable", "CoolMod")
        assert _cool_files(game) == _shipped(version)

    after = capture(game)
    assert after.files == active.files
    assert after.mods == {**active.mods, "CoolMod": (version, "enabled")}
    assert len(after.history) == len(active.history) + 4


def test_a_mod_enabled_again_can_be_updated_and_taken_out(game: Path, shelf: ForgeShelf) -> None:
    """The release after an enabling replaces all of the old one and goes away whole.

    ``until-2.txt`` reached the folder three steps before the update that drops
    it, so only ownership across all steps of the mod can find it.
    """
    untouched = managed_files(game)
    _bring_to(shelf, game, "2.0.0")
    services.disable_mod(game, "CoolMod")
    services.enable_mod(game, "CoolMod")

    shelf.upgrade(game, "CoolMod", "3.0.0", RELEASES["3.0.0"])
    assert _cool_files(game) == _shipped("3.0.0")

    services.remove_mod(game, "CoolMod")
    assert managed_files(game) == untouched


def test_an_update_drops_a_file_the_release_before_left_unchanged(game: Path, shelf: ForgeShelf) -> None:
    """After 1, 2 and 3 exactly the files of 3 lie in the folder, after one step each.

    ``until-2.txt`` did not change in the second release, so the step of that
    update does not mention it; it still has to go with the third.
    """
    _bring_to(shelf, game, "2.0.0")
    steps = len(services.history(game))

    shelf.upgrade(game, "CoolMod", "3.0.0", RELEASES["3.0.0"])

    assert _cool_files(game) == _shipped("3.0.0")
    assert len(services.history(game)) == steps + 1


@pytest.mark.parametrize("operation", ["disable", "remove", "enable", "update"])
def test_taking_back_the_single_step_restores_the_folder_before_it(
    game: Path, shelf: ForgeShelf, operation: str
) -> None:
    """Every operation is one step, and undoing that step undoes all of it.

    The step is taken back with git itself, the way a player would be helped
    out by hand; a step that left something unrecorded could not do that.
    """
    _bring_to(shelf, game, "2.0.0")
    if operation == "enable":
        services.disable_mod(game, "CoolMod")
    before = capture(game)

    if operation == "update":
        shelf.upgrade(game, "CoolMod", "3.0.0", RELEASES["3.0.0"])
    else:
        through_services(game, operation, "CoolMod")

    assert _cool_files(game) != {path: entry[0] for path, entry in before.files.items() if "CoolMod" in path}
    assert len(services.history(game)) == len(before.history) + 1
    git(game, "revert", "--no-edit", "HEAD")
    assert managed_files(game) == before.files


def test_a_removed_updated_mod_can_be_installed_again(game: Path, shelf: ForgeShelf) -> None:
    """Installing the first release after removing the second needs no force.

    Files of an older release that came back with the removal would stand in
    the way as files that are already there.
    """
    _bring_to(shelf, game, "2.0.0")
    services.remove_mod(game, "CoolMod")

    shelf.install(game, "CoolMod", "1.0.0", RELEASES["1.0.0"])

    assert _cool_files(game) == _shipped("1.0.0")
    assert mod_states(game)["CoolMod"] == ("1.0.0", "installed")


# --- folders an older version of sptmod worked on ----------------------------


@pytest.mark.parametrize("state", ["disabled", "removed"])
@pytest.mark.parametrize("version", ["2.0.0", "3.0.0"], ids=["one-update", "two-updates"])
def test_leftovers_of_an_older_version_go_with_the_next_operation(
    game: Path, shelf: ForgeShelf, version: str, state: str
) -> None:
    """Files an older version wrongly brought back vanish when any mod is changed.

    The mod changed next is an unrelated one, because the player has no reason
    to touch a mod that is shown as gone.
    """
    _bring_to(shelf, game, version)
    legacy_take_out(game, "CoolMod", state)
    assert _cool_files(game) == _shipped(VERSIONS[VERSIONS.index(version) - 1])

    services.disable_mod(game, "Neighbour")

    assert files_below(game, "CoolMod", "Neighbour") == set()
    assert not capture(game).unrecorded
    assert mod_states(game) == {"Neighbour": ("5.0.0", "disabled"), "CoolMod": (version, state)}


@pytest.mark.parametrize("version", ["2.0.0", "3.0.0"], ids=["one-update", "two-updates"])
def test_a_mod_an_older_version_disabled_is_enabled_whole(
    game: Path, shelf: ForgeShelf, version: str
) -> None:
    """The release that was active last returns, without remains of the one before.

    Also runs the mod through a second round, so the step that repaired it is
    shown to be a sound base for the next one.
    """
    _bring_to(shelf, game, version)
    legacy_take_out(game, "CoolMod", "disabled")

    services.enable_mod(game, "CoolMod")
    assert _cool_files(game) == _shipped(version)
    assert mod_states(game)["CoolMod"] == (version, "enabled")

    services.disable_mod(game, "CoolMod")
    assert _cool_files(game) == {}


@pytest.mark.parametrize("operation", ["disable", "remove"])
def test_a_mod_an_older_version_enabled_is_taken_out_whole(
    game: Path, shelf: ForgeShelf, operation: str
) -> None:
    """Both steps of the older version together still leave every file attributable.

    What it recorded when enabling was the last update once more, so the files
    of the first release belong to the mod only through its earlier steps.
    """
    _bring_to(shelf, game, "2.0.0")
    legacy_take_out(game, "CoolMod", "disabled")
    legacy_enable(game, "CoolMod")
    assert _cool_files(game) == _shipped("2.0.0")

    through_services(game, operation, "CoolMod")

    assert _cool_files(game) == {}
    assert files_below(game, "Neighbour") != set()


def test_a_mod_an_older_version_removed_can_be_installed_again(game: Path, shelf: ForgeShelf) -> None:
    """Remains of the removed mod do not block its next install.

    Without the repair every remaining file is reported as already provided,
    by a mod the player removed.
    """
    _bring_to(shelf, game, "2.0.0")
    legacy_take_out(game, "CoolMod", "removed")

    shelf.install(game, "CoolMod", "3.0.0", RELEASES["3.0.0"])

    assert _cool_files(game) == _shipped("3.0.0")
    assert mod_states(game)["CoolMod"] == ("3.0.0", "installed")


# --- two mods shipping the same file ------------------------------------------

SHARED = f"{PLUGINS}/Shared/common.dll"


@pytest.mark.parametrize("updated", [False, True], ids=["as-installed", "after-an-update"])
@pytest.mark.parametrize("operation", ["disable", "remove"])
def test_taking_out_the_mod_on_top_returns_the_file_below(
    game: Path, shelf: ForgeShelf, updated: bool, operation: str
) -> None:
    """The file of the first mod comes back when the mod forced over it leaves.

    The first mod would otherwise stay active without a file it needs, or with
    a file of a mod that is gone. Taking the first mod out afterwards leaves
    nothing of either.
    """
    untouched = managed_files(game)
    shelf.install(game, "Below", "1.0.0", {SHARED: "of Below"})
    below = managed_files(game)
    shelf.install(game, "Above", "1.0.0", {SHARED: "of Above 1", f"{MODS}/Above/mod.js": "1"}, force=True)
    if updated:
        shelf.publish("Above", "2.0.0", {SHARED: "of Above 2", f"{MODS}/Above/mod.js": "2"})
        shelf.update(game, "Above", force=True)

    through_services(game, operation, "Above")
    assert managed_files(game) == below

    services.remove_mod(game, "Below")
    assert managed_files(game) == untouched


def test_the_mod_below_cannot_leave_while_its_file_is_in_use(game: Path, shelf: ForgeShelf) -> None:
    """Taking out the first mod is refused, names the other one and changes nothing.

    The shared file now is the other mod's, so the first one can only go after
    it. Once the mod on top is gone, the first one leaves whole.
    """
    untouched = managed_files(game)
    shelf.install(game, "Below", "1.0.0", {SHARED: "of Below"})
    shelf.install(game, "Above", "1.0.0", {SHARED: "of Above"}, force=True)
    before = capture(game)

    with pytest.raises(ConflictError, match="Above"):
        services.remove_mod(game, "Below")

    assert capture(game).differences(before) == []
    services.remove_mod(game, "Above")
    services.remove_mod(game, "Below")
    assert managed_files(game) == untouched


def test_enabling_a_mod_whose_file_another_mod_provides_is_refused(game: Path, shelf: ForgeShelf) -> None:
    """A disabled mod does not come back over a file an active mod installed since.

    The refusal names that mod and leaves the folder alone; after removing it
    the disabled mod returns in the release that was active last.
    """
    _bring_to(shelf, game, "2.0.0")
    active = managed_files(game)
    services.disable_mod(game, "CoolMod")
    archive = mod_archive(shelf.archives, "Rival", "1.0.0", {f"{PLUGINS}/CoolMod/cool.dll": "of Rival"})
    services.install_from_archive(game, archive)
    before = capture(game)

    with pytest.raises(ConflictError, match="Rival"):
        services.enable_mod(game, "CoolMod")

    assert capture(game).differences(before) == []
    services.remove_mod(game, "Rival")
    services.enable_mod(game, "CoolMod")
    assert managed_files(game) == active
