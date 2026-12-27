"""The player's own mods next to Forge mods of the same name or GUID.

Somebody who changed a mod keeps its name and often its GUID. As long as they
have not said that it is the Forge mod, no operation may replace it, neither an
update nor the installation of something that needs a mod of that name.
"""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from assembly_builder import client_dll
from game_sequences import MODS, Files, capture, mod_archive, mod_states, package_json
from link_forge import LinkForge, Listing, adopt, content, links, mod_content, plugin_files
from sptmod.cli import app
from sptmod.core import services
from sptmod.core.errors import ConflictError

# Every change waits until the disk has written everything, which a slow one can take seconds for.
pytestmark = pytest.mark.timeout(60)

FORK: Files = {f"{MODS}/Library/package.json": package_json("Library", "0.1.0"), f"{MODS}/Library/lib.js": "my own"}
ORIGINAL: Files = {
    f"{MODS}/Library/package.json": package_json("Library", "1.0.0"),
    f"{MODS}/Library/lib.js": "theirs",
}
NEEDING = plugin_files("Needing", b"MZ needing")


@pytest.fixture
def needing(link_game: Path, link_forge: LinkForge) -> Listing:
    """A mod on the Forge that needs Library, which the Forge has as well."""
    library = link_forge.list_mod(8, "Library", guid="com.acme.library")
    link_forge.publish(library, "1.0.0", ORIGINAL)
    listing = link_forge.list_mod(9, "Needing", needs=[library])
    link_forge.publish(listing, "1.0.0", NEEDING)
    link_forge.sync(link_game)
    return listing


def _fork(root: Path, is_declined: bool) -> None:
    """Adopt the fork of Library and answer the question about it, or not."""
    adopt(root, FORK)
    if is_declined:
        services.unlink_mod(root, "Library")


@pytest.mark.parametrize("is_declined", [False, True], ids=["never-answered", "declined"])
@pytest.mark.parametrize(
    "arguments",
    [["Library"], ["Library", "--force"], [], ["--force"]],
    ids=["by-name", "by-name-forced", "everything", "everything-forced"],
)
def test_no_update_touches_a_fork(
    link_game: Path,
    link_forge: LinkForge,
    needing: Listing,
    monkeypatch: pytest.MonkeyPatch,
    is_declined: bool,
    arguments: list[str],
) -> None:
    """``sptmod update`` leaves the fork alone, also while a linked mod next to it is updated."""
    _fork(link_game, is_declined)
    adopt(link_game, NEEDING, version="1.0.0")
    link_forge.link(link_game, "Needing", needing)
    link_forge.publish(needing, "2.0.0", plugin_files("Needing", b"MZ 2"))
    monkeypatch.chdir(link_game)

    result = CliRunner().invoke(app, ["update", *arguments, "--yes"], env={"COLUMNS": "200"})

    assert result.exit_code == 0, result.output
    assert mod_content(link_game).items() >= content(FORK).items()
    assert mod_states(link_game) == {
        "Library": ("0.1.0", "installed"),
        "Needing": ("1.0.0", "installed") if "Library" in arguments else ("2.0.0", "updated"),
    }


@pytest.mark.parametrize("force", [False, True], ids=["plain", "forced"])
@pytest.mark.parametrize("is_declined", [False, True], ids=["never-answered", "declined"])
def test_a_fork_satisfies_a_dependency_of_its_name(
    link_game: Path, link_forge: LinkForge, needing: Listing, is_declined: bool, force: bool
) -> None:
    """The mod that needs Library is installed and the fork, although older, stays as it is."""
    _fork(link_game, is_declined)

    result = link_forge.install(link_game, needing, force=force)

    assert [entry.name for entry in result.plan.entries] == ["Needing"]
    assert mod_content(link_game) == content({**FORK, **NEEDING})
    assert links(link_game) == {"Library": "", "Needing": "9"}


@pytest.mark.parametrize("way", ["adopted", "from-a-file"])
def test_a_fork_under_another_name_satisfies_a_dependency_by_its_guid(
    link_game: Path, link_forge: LinkForge, needing: Listing, way: str
) -> None:
    """The game loads a plugin by its GUID, so a second one of the same GUID would get in its way."""
    fork = plugin_files("MyLib", client_dll("com.acme.Library", "My Library", "0.1.0"))
    if way == "adopted":
        adopt(link_game, fork)
    else:
        archive = mod_archive(link_game.parent, "unused", "0", {})
        link_forge.publish(link_forge.list_mod(99, "MyLib"), "0.1.0", fork)
        archive.write_bytes((link_game.parent / "published/mylib-0.1.0.zip").read_bytes())
        services.install_from_archive(link_game, archive, "MyLib", "0.1.0")

    result = link_forge.install(link_game, needing)

    assert [entry.name for entry in result.plan.entries] == ["Needing"]
    assert mod_content(link_game) == content({**fork, **NEEDING})


@pytest.mark.parametrize("force", [False, True], ids=["plain", "forced"])
def test_a_disabled_fork_is_not_replaced_by_a_dependency(
    link_game: Path, link_forge: LinkForge, needing: Listing, force: bool
) -> None:
    """Library would take the place of the disabled fork, which could not be enabled any more then."""
    _fork(link_game, is_declined=False)
    services.disable_mod(link_game, "Library")
    before = capture(link_game)

    with pytest.raises(ConflictError, match="Library"):
        link_forge.install(link_game, needing, force=force)

    assert not capture(link_game).differences(before)
    services.enable_mod(link_game, "Library")
    assert mod_content(link_game) == content(FORK)


@pytest.mark.parametrize("force", [False, True], ids=["plain", "forced"])
@pytest.mark.parametrize("is_disabled", [False, True], ids=["active", "disabled"])
def test_a_dependency_never_takes_the_place_of_an_unlinked_mod(
    link_game: Path, link_forge: LinkForge, needing: Listing, is_disabled: bool, force: bool
) -> None:
    """A fork that was renamed lies in the folder of the original, where the dependency would go.

    Force does not help, so the message does not advise it and says what does.
    """
    files = {**FORK, f"{MODS}/Library/package.json": package_json("My Library", "0.1.0")}
    adopt(link_game, files)
    if is_disabled:
        services.disable_mod(link_game, "My Library")
    before = capture(link_game)

    with pytest.raises(ConflictError) as refused:
        link_forge.install(link_game, needing, force=force)

    assert "My Library" in str(refused.value)
    assert "--force" not in str(refused.value)
    assert "Link it or remove it first" in str(refused.value)
    assert not capture(link_game).differences(before)


def test_a_dependency_still_replaces_a_linked_mod_by_force(
    link_game: Path, link_forge: LinkForge, needing: Listing
) -> None:
    """Only what nobody could get back is protected; a mod linked to another Forge mod is on the Forge."""
    other = link_forge.list_mod(5, "Other")
    link_forge.sync(link_game)
    files = {**FORK, f"{MODS}/Library/package.json": package_json("Other", "0.1.0")}
    adopt(link_game, files)
    link_forge.link(link_game, "Other", other)

    link_forge.install(link_game, needing, force=True)

    assert mod_content(link_game) == content({**ORIGINAL, **NEEDING})


def test_a_mod_linked_to_another_mod_does_not_satisfy_by_its_name(
    link_game: Path, link_forge: LinkForge, needing: Listing
) -> None:
    """Two Forge mods can share a name. The link says which one it is, so the dependency is still missing."""
    namesake = link_forge.list_mod(5, "Library")
    link_forge.sync(link_game)
    adopt(link_game, {f"{MODS}/Namesake/package.json": package_json("Library", "9.0.0")})
    link_forge.link(link_game, "Library", namesake)

    plan = services.plan_mod_install(
        link_game, needing.mod_id, db_path=link_forge.db_path, client=link_forge.client
    )

    assert [entry.name for entry in plan.entries] == ["Library", "Needing"]
