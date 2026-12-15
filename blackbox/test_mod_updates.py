"""Updating mods from the Forge, several times, and what happens afterwards."""

from dataclasses import dataclass
from pathlib import Path

import pytest

from blackbox.archives import ModBuild, combined_mod, server_mod
from blackbox.forge import FakeForge
from blackbox.forge_catalog import PublishedMod
from blackbox.json_values import as_list, as_object
from blackbox.known_bugs import known_bug
from blackbox.operations import Operations
from blackbox.snapshot import Tree


@dataclass(frozen=True)
class Scene:
    """A game with one updatable mod and one bystander.

    Attributes:
        operations: The operations on the game.
        listing: The updatable mod on the Forge.
        builds: Its three versions, oldest first; only the first is published.
        without_mod: The game folder before the mod was installed.
    """

    operations: Operations
    forge: FakeForge
    listing: PublishedMod
    builds: tuple[ModBuild, ModBuild, ModBuild]
    without_mod: Tree

    def tree(self, build: ModBuild) -> Tree:
        """Return the game folder with exactly ``build`` of the mod installed."""
        layout = self.operations.sptmod.game.layout
        return self.without_mod.with_files(build.installed(layout), executable=build.programs(layout))

    def update_to(self, build: ModBuild) -> None:
        """Publish ``build`` and update the installed mod to it."""
        self.forge.publish_version(self.listing, build.version, build.archive())
        self.operations.update("BigMap").arranged()

    def check(self, tree: Tree, version: str, state: str) -> None:
        """Assert the complete state, the bystander unchanged."""
        self.operations.sptmod.check(tree, [("Bystander", "1.0.0", "installed"), ("BigMap", version, state)])


@pytest.fixture
def scene(managed: Operations, forge: FakeForge, tmp_path: Path) -> Scene:
    """Install a bystander and version 1.0.0 of the mod.

    Version 1.1.0 changes one file, adds two and drops one; version 2.0.0
    changes a file again, adds one and drops one that 1.1.0 brought.
    """
    first = combined_mod(
        "BigMap",
        "1.0.0",
        server_files={"changing.json": b"1", "early.json": b"gone in 1.1", "steady.json": b"same in all"},
        client_files={"maps/old.bundle": b"old"},
    )
    second = first.evolve(
        "1.1.0",
        write={
            first.server("changing.json"): b"2",
            first.server("deep/er/new.json"): b"new",
            first.client("second.dll"): b"second",
        },
        drop=[first.server("early.json")],
    )
    third = second.evolve(
        "2.0.0",
        write={first.server("changing.json"): b"3", first.server("run.sh"): b"#!/bin/sh\n"},
        drop=[first.server("deep/er/new.json")],
    )
    sptmod = managed.sptmod
    managed.install_archive(server_mod("Bystander").write_archive(tmp_path)).arranged()
    without_mod = sptmod.game.tree()
    listing = forge.publish_mod("BigMap")
    forge.publish_version(listing, first.version, first.archive())
    sptmod.arrange_rpc("sync_catalog")
    managed.install_from_forge("BigMap").arranged()
    return Scene(managed, forge, listing, (first, second, third), without_mod)


def test_consecutive_updates_leave_exactly_the_new_version(scene: Scene) -> None:
    """Update twice, with files added, changed and dropped each time.

    After each update the folder holds exactly the files of that version and
    the bystander is untouched. With nothing newer published an update is a
    no-op.
    """
    for build in scene.builds[1:]:
        scene.forge.publish_version(scene.listing, build.version, build.archive())
        scene.operations.update("BigMap").expect_success()
        scene.check(scene.tree(build), build.version, "updated")

    scene.operations.update("BigMap").expect_success()
    scene.check(scene.tree(scene.builds[2]), "2.0.0", "updated")


@known_bug("j1t", "a file 1.1.0 left unchanged and 2.0.0 dropped is still there after the update")
def test_a_file_dropped_after_an_unchanged_version_is_gone(scene: Scene) -> None:
    """Update past a version that did not touch a file to one that drops it.

    The game loads whatever lies in a mod folder, so a file no version ships
    any more must not survive, however long ago it was last changed.
    """
    first, second, third = scene.builds
    scene.update_to(second)
    final = third.evolve("2.0.0", drop=[first.server("steady.json"), first.client("maps/old.bundle")])
    scene.update_to(final)

    scene.check(scene.tree(final), "2.0.0", "updated")


@pytest.mark.parametrize("updates", [pytest.param(1, id="after-one-update"), pytest.param(2, id="after-two-updates")])
@known_bug("j1t", "the files of the previous version return")
def test_disabling_an_updated_mod_takes_all_its_files_away(scene: Scene, updates: int) -> None:
    """Update, then disable: no file of any version may be left for the game to load."""
    for build in scene.builds[1 : updates + 1]:
        scene.update_to(build)

    scene.operations.disable("BigMap").expect_success()

    scene.check(scene.without_mod, scene.builds[updates].version, "disabled")


@pytest.mark.parametrize("updates", [pytest.param(1, id="after-one-update"), pytest.param(2, id="after-two-updates")])
@known_bug("j1t", "the files of the previous version return")
def test_removing_an_updated_mod_takes_all_its_files_away(scene: Scene, updates: int) -> None:
    """Update, then remove: no file of any version may be left for the game to load."""
    for build in scene.builds[1 : updates + 1]:
        scene.update_to(build)

    scene.operations.remove("BigMap").expect_success()

    scene.check(scene.without_mod, scene.builds[updates].version, "removed")


def test_enabling_an_updated_mod_restores_the_last_version(scene: Scene) -> None:
    """Update twice, disable and enable: the newest version is back, complete.

    Only the end is compared here, because what disabling leaves behind has
    its own scenario.
    """
    for build in scene.builds[1:]:
        scene.update_to(build)
    scene.operations.disable("BigMap").arranged()

    scene.operations.enable("BigMap").expect_success()

    scene.check(scene.tree(scene.builds[2]), "2.0.0", "enabled")


def test_the_update_check_sorts_the_installed_mods(scene: Scene) -> None:
    """Ask for updates with one mod in every situation the Forge can answer.

    One has an update, one is current, one is held back by another mod's
    requirement and one was installed from an archive the Forge has no mod
    for. Asking must change nothing.
    """
    operations, forge, sptmod = scene.operations, scene.forge, scene.operations.sptmod
    forge.publish_version(scene.listing, "1.1.0", scene.builds[1].archive())
    library, consumer = server_mod("Library"), server_mod("Consumer")
    library_listing = forge.publish_mod("Library")
    forge.publish_version(library_listing, "1.0.0", library.archive())
    consumer_listing = forge.publish_mod("Consumer")
    forge.publish_version(consumer_listing, "1.0.0", consumer.archive(), needs={"Library": "~1.0.0"})
    sptmod.arrange_rpc("sync_catalog")
    operations.install_from_forge("Consumer").arranged()
    forge.publish_version(library_listing, "2.0.0", library.evolve("2.0.0").archive())
    before, mods = sptmod.game.tree(), sptmod.mods()

    report = as_object(sptmod.rpc("check_updates").data)

    available = [as_object(entry) for entry in as_list(report["available"])]
    blocked = [as_object(entry) for entry in as_list(report["blocked"])]
    assert [(entry["name"], entry["new_version"]) for entry in available] == [("BigMap", "1.1.0")]
    assert [(entry["name"], entry["blocking_mods"]) for entry in blocked] == [("Library", ["Consumer"])]
    assert report["up_to_date"] == ["Consumer"]
    assert report["skipped"] == ["Bystander"]
    sptmod.check(before, mods)


@known_bug("3cx", "the update check offers the Forge mod of the same name, and the update installs it")
def test_a_local_fork_is_never_updated_by_its_name(managed: Operations, forge: FakeForge, tmp_path: Path) -> None:
    """Install a fork from an archive while the Forge lists a mod of that name.

    The fork is the player's own work. The check has to report it as unknown
    to the Forge, and an update has to leave its files alone.
    """
    sptmod = managed.sptmod
    fork = server_mod("Realism", "1.0.0", files={"mine.js": b"my own work"})
    original = server_mod("Realism", "1.0.0")
    listing = forge.publish_mod("Realism")
    forge.publish_version(listing, "1.0.0", original.archive())
    forge.publish_version(listing, "1.1.0", original.evolve("1.1.0").archive())
    sptmod.arrange_rpc("sync_catalog")
    managed.install_archive(fork.write_archive(tmp_path)).arranged()
    before = sptmod.game.tree()

    managed.update("Realism").expect_success()

    sptmod.check(before, [("Realism", "1.0.0", "installed")])
    report = as_object(sptmod.rpc("check_updates").data)
    assert (report["available"], report["skipped"]) == ([], ["Realism"])
