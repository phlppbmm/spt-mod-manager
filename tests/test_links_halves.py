"""A mod with a server and a client half that are managed as two mods.

That is what adopting makes of nearly every bigger mod. On the Forge it is one
mod with one archive, so both halves share the link and get the new version
together, each keeping its name, its settings and whether it is on.
"""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from game_sequences import MODS, PLUGINS, capture, mod_states, package_json, write_files
from link_forge import (
    CLIENT,
    SERVER,
    LinkForge,
    adopt,
    adopt_halves,
    client_half,
    content,
    links,
    mod_content,
    server_half,
)
from sptmod.cli import app
from sptmod.core import services
from sptmod.core.errors import ConflictError

# Every change waits until the disk has written everything, which a slow one can take seconds for.
pytestmark = pytest.mark.timeout(60)

SERVER_CONFIG, CLIENT_CONFIG = f"{MODS}/Cool/config.txt", f"{PLUGINS}/Cool/config.txt"


def _link_both(root: Path, forge: LinkForge) -> None:
    """Link both halves to the mod they are."""
    services.link_mods(root, [services.ModLink(name, 7) for name in (SERVER, CLIENT)], db_path=forge.db_path)


@pytest.mark.parametrize(("name", "other"), [(SERVER, CLIENT), (CLIENT, SERVER)], ids=["server", "client"])
def test_updating_one_half_updates_both(link_game: Path, link_forge: LinkForge, name: str, other: str) -> None:
    """Whichever half is named, both have the new version in one go.

    Names and edited settings stay, each half keeps its own files, and nothing
    is left to update.
    """
    adopt_halves(link_game, link_forge)
    _link_both(link_game, link_forge)
    write_files(link_game, {SERVER_CONFIG: "my server", CLIENT_CONFIG: "my client"})

    result = link_forge.update(link_game, name)

    new = {**server_half("2.0.0"), **client_half("2.0.0")}
    assert mod_content(link_game) == {**content(new), SERVER_CONFIG: b"my server", CLIENT_CONFIG: b"my client"}
    assert mod_states(link_game) == {SERVER: ("2.0.0", "updated"), CLIENT: ("2.0.0", "updated")}
    assert links(link_game) == {SERVER: "7", CLIENT: "7"}
    assert {file.path for file in services.mod_files(link_game, name)}.isdisjoint(
        file.path for file in services.mod_files(link_game, other)
    )
    assert (result.name, result.previous_version, result.version) == (name, "1.0.0", "2.0.0")
    assert {file.path.parts[0] for file in result.files} == {"SPT", "BepInEx"}
    assert sorted(link_forge.check(link_game).up_to_date) == [SERVER, CLIENT]


def test_each_half_can_be_taken_out_on_its_own_after_the_update(link_game: Path, link_forge: LinkForge) -> None:
    """The common update leaves two mods, not one: disabling one half leaves the other whole."""
    adopt_halves(link_game, link_forge)
    _link_both(link_game, link_forge)
    link_forge.update(link_game, SERVER)

    services.disable_mod(link_game, CLIENT)

    # The settings counted as edited and were kept, as with every adopted mod.
    assert mod_content(link_game) == content({**server_half("2.0.0"), SERVER_CONFIG: "server settings of 1.0.0"})


def test_updating_everything_updates_both_halves_once(
    link_game: Path, link_forge: LinkForge, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``sptmod update`` lists both halves; the second has nothing left to do, which is no error."""
    adopt_halves(link_game, link_forge)
    _link_both(link_game, link_forge)
    steps = len(services.history(link_game))
    monkeypatch.chdir(link_game)

    result = CliRunner().invoke(app, ["update", "--yes"], env={"COLUMNS": "200"})

    assert result.exit_code == 0, result.output
    assert mod_states(link_game) == {SERVER: ("2.0.0", "updated"), CLIENT: ("2.0.0", "updated")}
    updates = [commit for commit in services.history(link_game)[:-steps] if "Mod-Version" in commit.trailers]
    assert sorted(commit.trailers["Mod"] for commit in updates) == [SERVER, CLIENT]


def test_halves_in_different_versions_meet_in_the_new_one(link_game: Path, link_forge: LinkForge) -> None:
    """The older half decides what the Forge is asked; the newer one is already up to date."""
    adopt_halves(link_game, link_forge, "1.0.0", "2.0.0")
    _link_both(link_game, link_forge)

    report = link_forge.check(link_game)
    link_forge.update(link_game, SERVER)

    assert link_forge.queries[0] == {"7": "1.0.0"}
    assert [(entry.name, entry.installed_version) for entry in report.available] == [(SERVER, "1.0.0")]
    assert report.up_to_date == [CLIENT]
    assert mod_states(link_game) == {SERVER: ("2.0.0", "updated"), CLIENT: ("2.0.0", "updated")}


def test_a_half_without_a_comparable_version_does_not_decide_the_question(
    link_game: Path, link_forge: LinkForge
) -> None:
    """The Forge is asked in the version of the other half, and both get the offer."""
    adopt_halves(link_game, link_forge, "nightly", "1.0.0")
    _link_both(link_game, link_forge)

    report = link_forge.check(link_game)

    assert link_forge.queries == [{"7": "1.0.0"}]
    assert sorted((entry.name, entry.installed_version) for entry in report.available) == [
        (SERVER, "nightly"),
        (CLIENT, "1.0.0"),
    ]


def test_a_disabled_half_stays_off_until_it_is_enabled(link_game: Path, link_forge: LinkForge) -> None:
    """The update leaves out the files of that half. Enabled again it has its old version and can follow."""
    adopt_halves(link_game, link_forge)
    _link_both(link_game, link_forge)
    services.disable_mod(link_game, CLIENT)

    link_forge.update(link_game, SERVER)

    assert mod_states(link_game) == {SERVER: ("2.0.0", "updated"), CLIENT: ("1.0.0", "disabled")}
    assert not [path for path in mod_content(link_game) if path.startswith(PLUGINS)]

    services.enable_mod(link_game, CLIENT)
    link_forge.update(link_game, CLIENT)

    assert mod_states(link_game) == {SERVER: ("2.0.0", "updated"), CLIENT: ("2.0.0", "updated")}
    assert mod_content(link_game)[f"{PLUGINS}/Cool/data.txt"] == b"client 2.0.0"


@pytest.mark.parametrize("force", [False, True], ids=["plain", "forced"])
@pytest.mark.parametrize("is_declined", [False, True], ids=["never-answered", "declined"])
def test_an_unlinked_half_blocks_the_update(
    link_game: Path, link_forge: LinkForge, is_declined: bool, force: bool
) -> None:
    """The other half may be a fork, so its files are not replaced along the way, also not by force."""
    listing = adopt_halves(link_game, link_forge)
    link_forge.link(link_game, SERVER, listing)
    if is_declined:
        services.unlink_mod(link_game, CLIENT)
    before = capture(link_game)

    with pytest.raises(ConflictError) as refused:
        link_forge.update(link_game, SERVER, force=force)

    assert CLIENT in str(refused.value)
    assert not capture(link_game).differences(before)


@pytest.mark.parametrize("force", [False, True], ids=["plain", "forced"])
def test_a_disabled_unlinked_half_blocks_the_update_as_well(
    link_game: Path, link_forge: LinkForge, force: bool
) -> None:
    """The new version would take the place the disabled fork returns to, so it could not be enabled."""
    listing = adopt_halves(link_game, link_forge)
    link_forge.link(link_game, SERVER, listing)
    services.disable_mod(link_game, CLIENT)
    before = capture(link_game)

    with pytest.raises(ConflictError) as refused:
        link_forge.update(link_game, SERVER, force=force)

    assert CLIENT in str(refused.value)
    assert not capture(link_game).differences(before)
    services.enable_mod(link_game, CLIENT)
    assert mod_content(link_game) == content({**server_half("1.0.0"), **client_half("1.0.0")})


def test_a_forced_update_says_what_helps_instead(link_game: Path, link_forge: LinkForge) -> None:
    """Advising force to somebody who used it is no help; linking or removing the other mod is."""
    listing = adopt_halves(link_game, link_forge)
    link_forge.link(link_game, SERVER, listing)

    with pytest.raises(ConflictError) as refused:
        link_forge.update(link_game, SERVER, force=True)

    message = str(refused.value).casefold()
    assert "link" in message
    assert "remove" in message
    assert "--force" not in message


@pytest.mark.parametrize("state", ["taken", "linked"])
def test_a_disabled_mod_that_cannot_lose_its_place_is_no_obstacle(
    link_game: Path, link_forge: LinkForge, state: str
) -> None:
    """Only a disabled fork whose place is still free is protected.

    Where the player put the Forge mod into the place of the fork, the update of
    that mod takes nothing more from it. A linked mod can be had from the Forge.
    """
    fork = {f"{MODS}/Cool/package.json": package_json("My Cool", "0.1.0"), f"{MODS}/Cool/Cool.dll": "mine"}
    listing = link_forge.list_mod(7, "Cool")
    link_forge.publish(listing, "1.0.0", {f"{MODS}/Cool/Cool.dll": "theirs"})
    second = {f"{MODS}/Cool/Cool.dll": "theirs, newer"}
    other = link_forge.list_mod(8, "Other")
    link_forge.sync(link_game)
    adopt(link_game, fork)
    if state == "linked":
        link_forge.link(link_game, "My Cool", other)
    services.disable_mod(link_game, "My Cool")
    link_forge.install(link_game, listing)
    link_forge.publish(listing, "2.0.0", second)

    result = link_forge.update(link_game, "Cool")

    assert result.version == "2.0.0"
    assert mod_content(link_game) == content(second)
    assert mod_states(link_game)["My Cool"] == ("0.1.0", "disabled")


@pytest.mark.parametrize(
    ("server_version", "client_version"), [("1.0.0", "2.0.0"), ("2.0.0", "1.0.0")], ids=["old-server", "old-client"]
)
def test_the_mod_browser_shows_the_update_of_the_older_half(
    link_game: Path, link_forge: LinkForge, server_version: str, client_version: str
) -> None:
    """The Forge has one row for both halves, and the half that is behind stands for it."""
    adopt_halves(link_game, link_forge, server_version, client_version)
    _link_both(link_game, link_forge)

    (row,) = [row for row in services.browse_catalog(link_game, db_path=link_forge.db_path) if not row.local]

    assert (row.state, row.installed_version) == ("update_available", "1.0.0")


def test_the_mod_browser_goes_by_the_active_half(link_game: Path, link_forge: LinkForge) -> None:
    """A disabled half is behind, but nothing of it would be updated, so the row says up to date."""
    adopt_halves(link_game, link_forge)
    _link_both(link_game, link_forge)
    services.disable_mod(link_game, CLIENT)
    link_forge.update(link_game, SERVER)

    (row,) = [row for row in services.browse_catalog(link_game, db_path=link_forge.db_path) if not row.local]

    assert (row.state, row.installed_version) == ("installed", "2.0.0")


def test_a_file_of_a_third_mod_still_blocks_both_halves(link_game: Path, link_forge: LinkForge) -> None:
    """Only the files of the two halves are free to be replaced."""
    listing = adopt_halves(link_game, link_forge)
    _link_both(link_game, link_forge)
    adopt(link_game, {f"{PLUGINS}/Shared/shared.txt": "of the third mod"})
    files = {**server_half("3.0.0"), **client_half("3.0.0"), f"{PLUGINS}/Shared/shared.txt": "of Cool"}
    link_forge.publish(listing, "3.0.0", files)
    before = capture(link_game)

    with pytest.raises(ConflictError, match="shared.txt is already provided by mod Shared"):
        link_forge.update(link_game, CLIENT)

    assert not capture(link_game).differences(before)


def test_a_version_without_one_of_the_halves_empties_that_half(link_game: Path, link_forge: LinkForge) -> None:
    """A mod that became a pure server mod leaves no old client files behind for the game to load.

    Both halves are in the new version then, and the empty one can still be removed.
    """
    listing = adopt_halves(link_game, link_forge)
    _link_both(link_game, link_forge)
    link_forge.publish(listing, "3.0.0", server_half("3.0.0"))

    link_forge.update(link_game, CLIENT)

    expected = content({**server_half("3.0.0"), SERVER_CONFIG: "server settings of 1.0.0"})
    assert mod_content(link_game) == expected
    assert mod_states(link_game) == {SERVER: ("3.0.0", "updated"), CLIENT: ("3.0.0", "updated")}
    assert sorted(link_forge.check(link_game).up_to_date) == [SERVER, CLIENT]

    services.remove_mod(link_game, CLIENT)

    assert mod_content(link_game) == expected
    assert links(link_game) == {SERVER: "7"}
