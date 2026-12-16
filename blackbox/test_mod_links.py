"""Linking mods that were installed by hand to the Forge mods they are.

Such a mod has the version its DLL says, with four numbers, which the Forge
never published in that form; it leaves the mod out of its answer then. And the
Forge may have a mod of the same name that is another one altogether.
"""

from pathlib import Path

import pytest

from blackbox.archives import ModBuild, client_mod, combined_mod, server_mod
from blackbox.assemblies import plugin_library
from blackbox.driver import Sptmod
from blackbox.forge import FakeForge
from blackbox.forge_catalog import PublishedMod
from blackbox.json_values import Json, as_list, as_object
from blackbox.layouts import PLUGINS_ROOT
from blackbox.operations import Operations, either

_SETTINGS = b'{"range": 42}'


def _looter(listing: PublishedMod, version: str) -> ModBuild:
    """Return the client mod Looter, whose DLL adds a fourth number to ``version``."""
    files = {
        "Looter.dll": plugin_library(listing.guid, "Looter", f"{version}.0"),
        "config.json": b'{"range": 10}',
        "data.bin": version.encode(),
    }
    return client_mod("Looter", version, files=files)


def _adopt(operations: Operations, target: str) -> None:
    """Adopt the mod at ``target``."""
    either(operations, ["adopt", target], "adopt_mod", target=target).arranged()


def _link(operations: Operations, name: str, listing: PublishedMod) -> None:
    """Link the mod ``name`` to ``listing``."""
    links: Json = [{"name": name, "mod_id": listing.mod_id}]
    either(operations, ["link", name, str(listing.mod_id)], "link_mods", links=links).expect_success()


def _unlink(operations: Operations, name: str) -> None:
    """Take the link of ``name`` away, or decline it."""
    either(operations, ["unlink", name], "unlink_mod", name=name).expect_success()


def _suggestions(sptmod: Sptmod) -> dict[Json, tuple[list[Json], Json]]:
    """Return the Forge IDs suggested for every mod, and whether that is clear."""
    found = as_object(sptmod.rpc("suggest_links").data)
    return {
        item["name"]: ([as_object(entry)["mod_id"] for entry in as_list(item["candidates"])], item["clear"])
        for item in map(as_object, as_list(found["suggestions"]))
    }


@pytest.fixture
def looter(managed: Operations, forge: FakeForge) -> PublishedMod:
    """Looter in two versions on the Forge, and the older one adopted with edited settings."""
    listing = forge.publish_mod("Looter")
    sptmod = managed.sptmod
    for version in ("3.0.0", "3.1.0"):
        forge.publish_version(listing, version, _looter(listing, version).archive())
    sptmod.arrange_rpc("sync_catalog")
    sptmod.game.place(_looter(listing, "3.0.0"))
    sptmod.game.write({f"{PLUGINS_ROOT}/Looter/config.json": _SETTINGS})
    _adopt(managed, f"{PLUGINS_ROOT}/Looter")
    return listing


def test_an_adopted_mod_is_suggested_linked_and_updated(managed: Operations, looter: PublishedMod) -> None:
    """Take a mod installed by hand all the way to its next version.

    The suggestion goes by the identifier in the DLL, linking changes no file,
    and the update brings the new files and keeps the edited settings.
    """
    sptmod = managed.sptmod
    before = sptmod.game.tree()
    assert _suggestions(sptmod) == {"Looter": ([looter.mod_id], True)}

    _link(managed, "Looter", looter)
    sptmod.check(before, [("Looter", "3.0.0.0", "installed")], exact_modes=True)
    assert not _suggestions(sptmod)
    managed.update("Looter").expect_success()

    new = _looter(looter, "3.1.0").installed(sptmod.game.layout)
    expected = before.with_files({**new, f"{PLUGINS_ROOT}/Looter/config.json": _SETTINGS})
    sptmod.check(expected, [("Looter", "3.1.0", "updated")])


def test_unlinking_ends_the_updates(managed: Operations, looter: PublishedMod) -> None:
    """Link a mod, take the link away and update: there is nothing to do and the question stays away."""
    sptmod = managed.sptmod
    _link(managed, "Looter", looter)
    _unlink(managed, "Looter")
    before = sptmod.game.tree()

    managed.update("Looter").expect_success()

    report = as_object(sptmod.rpc("check_updates").data)
    assert (report["available"], report["skipped"]) == ([], ["Looter"])
    assert not _suggestions(sptmod)
    sptmod.check(before, [("Looter", "3.0.0.0", "installed")])


@pytest.mark.usefixtures("looter")
def test_a_declined_suggestion_does_not_come_back(managed: Operations) -> None:
    """Decline, then disable, enable and sync the mod list again: the mod is not asked about."""
    sptmod = managed.sptmod
    _unlink(managed, "Looter")

    for change in (managed.disable, managed.enable):
        change("Looter").arranged()
        assert not _suggestions(sptmod)
    sptmod.arrange_rpc("sync_catalog", full=True)

    assert not _suggestions(sptmod)


def test_the_two_parts_of_a_mod_are_updated_together(managed: Operations, forge: FakeForge) -> None:
    """Adopt a mod with a server and a client part, link all that is clear and update one of them.

    Both parts are listed on their own and share the link. One update brings
    the new version to both.
    """
    sptmod = managed.sptmod
    listing = forge.publish_mod("BigMap", author="BigMap author")
    old, new = (
        combined_mod(
            "BigMap", version, client_files={"BigMap.dll": plugin_library(listing.guid, "BigMap", f"{version}.0")}
        )
        for version in ("1.4.0", "1.5.0")
    )
    for build in (old, new):
        forge.publish_version(listing, build.version, build.archive())
    sptmod.arrange_rpc("sync_catalog")
    sptmod.game.place(old)
    before = sptmod.game.tree()
    for folder in (sptmod.game.layout.mods, PLUGINS_ROOT):
        _adopt(managed, f"{folder}/BigMap")
    assert _suggestions(sptmod) == dict.fromkeys(("BigMap", "BigMap (client)"), ([listing.mod_id], True))

    linked = sptmod.cli("link", "--all", "--yes")
    assert linked.exit_code == 0, linked.describe()
    managed.update("BigMap (client)").expect_success()

    sptmod.check(
        before.with_files(new.installed(sptmod.game.layout)),
        [("BigMap", "1.5.0", "updated"), ("BigMap (client)", "1.5.0", "updated")],
    )


@pytest.mark.parametrize("is_declined", [False, True], ids=["never-answered", "declined"])
def test_a_fork_outlives_updates_and_what_depends_on_its_name(
    managed: Operations, forge: FakeForge, looter: PublishedMod, is_declined: bool
) -> None:
    """Adopt a fork of a library, update everything by force and install a mod that needs the library.

    The fork has the name of a Forge mod in a newer version. The linked mod
    next to it is updated and the dependent mod installed, and no byte of the
    fork changes.
    """
    sptmod = managed.sptmod
    layout = sptmod.game.layout
    fork = server_mod("Library", "0.9.0", files={"mine.js": b"my own work"})
    library = forge.publish_mod("Library")
    forge.publish_version(library, "1.0.0", server_mod("Library").archive())
    dependent = server_mod("Dependent")
    forge.publish_version(
        forge.publish_mod("Dependent"), "1.0.0", dependent.archive(), needs={"Library": "^1.0.0"}
    )
    sptmod.arrange_rpc("sync_catalog")
    sptmod.game.place(fork)
    _adopt(managed, f"{layout.mods}/Library")
    if is_declined:
        _unlink(managed, "Library")
    _link(managed, "Looter", looter)
    before = sptmod.game.tree()

    updated = sptmod.cli("update", "--force", "--yes")
    assert updated.exit_code == 0, updated.describe()
    either(
        managed, ["install", "Dependent", "--force", "--yes"], "install_mod", mod_id_or_name="Dependent", force=True
    ).expect_success()

    new = {**_looter(looter, "3.1.0").installed(layout), f"{PLUGINS_ROOT}/Looter/config.json": _SETTINGS}
    sptmod.check(
        before.with_files({**new, **dependent.installed(layout)}),
        [("Library", "0.9.0", "installed"), ("Looter", "3.1.0", "updated"), ("Dependent", "1.0.0", "installed")],
    )


def test_without_forge_and_mod_list_everything_else_works(managed: Operations, tmp_path: Path) -> None:
    """Adopt, ask for suggestions and toggle while the Forge is out of reach and was never synced.

    The suggestions answer with the reason, and a command that needs the
    Forge ID says the same instead of failing in another way.
    """
    sptmod = managed.sptmod
    # Nothing listens on the port of the discard service.
    sptmod.environment.extra["SPTMOD_FORGE_URL"] = "http://127.0.0.1:9/api/v0"
    managed.install_archive(server_mod("Other").write_archive(tmp_path)).arranged()
    sptmod.game.place(client_mod("Looter"))
    _adopt(managed, f"{PLUGINS_ROOT}/Looter")
    before = sptmod.game.tree()

    found = as_object(sptmod.rpc("suggest_links").data)
    listed, linked, unlinked = sptmod.cli("links"), sptmod.cli("link", "Looter"), sptmod.cli("unlink", "Looter")

    assert found["suggestions"] == []
    assert "sync the catalog" in str(found["notice"])
    assert (listed.exit_code, linked.exit_code, unlinked.exit_code) == (0, 1, 0)
    assert "sync the catalog" in listed.output
    assert "sync the catalog" in linked.errors
    for change in (managed.disable, managed.enable):
        change("Looter").expect_success()
    sptmod.check(before, [("Looter", "0.0.0", "enabled"), ("Other", "1.0.0", "installed")])
