"""Every operation, disturbed at every one of its steps, ends old or new.

Each scenario prepares a small game folder with everything a fault could
damage: a neighbouring mod whose settings the player edited, an unsecured
change of the player profile and a BepInEx configuration. ``fault_injection``
then kills the operation, refuses it one step, or lets the disk run full, at
the first step, the second and so on. After the next ordinary operation the
files, the mod list and the recorded history have to be completely the old or
completely the new ones. A step recorded as the player's own change that was
really interrupted work shows up in the history and fails the comparison.

On the original code only ``spt-undo`` held, because one single git call did all
of its work; those three cases guard against regressions.
"""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import respx

from conftest import clean_repo_at
from fault_injection import (
    Fault,
    Operation,
    Scenario,
    problems_at_every_step,
    problems_settling_twice,
    settled_states,
)
from fixture_types import ClientFactory, MakeArchive
from fixtures_spt import SptReleaseSource, write_client_exe, write_loader_and_core
from forge_install_env import dep_node, echo_dependencies, mock_download, seed_target
from game_sequences import MODS, PLUGINS, Files, ForgeShelf, mod_archive, write_files
from localsource_builds import write_build
from pe_builder import build_synthetic_exe
from profile_cleanup_corpus import MOD_ITEM_ID, OTHER_ITEM_ID
from spt_database import write_vanilla_database
from sptmod.core import services

pytestmark = pytest.mark.timeout(180)

ITEMS = json.dumps({MOD_ITEM_ID: {"_id": MOD_ITEM_ID, "_name": "item"}})
SETTINGS = f"{MODS}/CoolMod/config.json"
SHARED = f"{PLUGINS}/Neighbour/neighbour.dll"
# What CoolMod and its player wrote while playing and nobody ever recorded.
GENERATED: Files = {
    f"{MODS}/CoolMod/cache/generated.bin": b"written while\x00playing\r\n",
    f"{MODS}/CoolMod/Presets/mein Größtes.json": "hours of work",
}
FIRST = {
    f"{MODS}/CoolMod/mod.js": "code of 1.0.0",
    f"{MODS}/CoolMod/db/templates/items.json": ITEMS,
    f"{MODS}/CoolMod/old/dropped.txt": "only in 1.0.0",
    SETTINGS: "default",
}
SECOND = {
    f"{MODS}/CoolMod/mod.js": "code of 2.0.0",
    f"{MODS}/CoolMod/db/templates/items.json": ITEMS,
    f"{MODS}/CoolMod/new/added.txt": "only in 2.0.0",
    SETTINGS: "default",
}


@dataclass
class Workshop:
    """What the scenarios prepare their folder and their operation with."""

    root: Path
    runtime_root: Path
    work: Path
    shelf: ForgeShelf
    releases: SptReleaseSource
    make_archive: MakeArchive
    halts: list[Operation] = field(default_factory=list[Operation])


@pytest.fixture
def workshop(
    tmp_path: Path, respx_router: respx.MockRouter, client_factory: ClientFactory, db_path: Path, *,
    spt_release_source: SptReleaseSource, make_archive: MakeArchive,
) -> Workshop:
    """Two empty game folders, one per layout, with the Forge and the SPT releases mocked."""
    root, runtime_root = tmp_path / "template", tmp_path / "runtime-template"
    write_files(root, {"SPT/SPT_Data/configs/core.json": json.dumps({"sptVersion": "4.1.0"})})
    write_vanilla_database(root)
    core = json.dumps({"compatibleTarkovVersion": "0.16.9.40743"})
    write_files(
        runtime_root,
        {
            "SPT_Runtime/SPT.Server.exe": build_synthetic_exe("4.1.0"),
            "SPT_Runtime/SPT_Data/configs/core.json": core,
            "SPT_Runtime/SPT_Data/database/dropped.json": "only in 4.1.0",
        },
    )
    write_loader_and_core(runtime_root)
    write_client_exe(runtime_root)
    shelf = ForgeShelf(respx_router, client_factory(), db_path, tmp_path / "releases")
    return Workshop(root, runtime_root, tmp_path, shelf, spt_release_source, make_archive)


def _inhabited(shop: Workshop, root: Path) -> None:
    """Set the folder up with two unrelated mods and a player who has been playing.

    ``Neighbour`` carries an edit of its settings, ``Switch`` is the mod the
    next operation disables.
    """
    runtime = "SPT" if (root / "SPT").is_dir() else "SPT_Runtime"
    profiles = f"{runtime}/user/profiles"
    for folder in (f"{runtime}/user/mods", PLUGINS):
        (root / folder).mkdir(parents=True)
    write_files(
        root,
        {
            f"{profiles}/abc.json": "{}",
            f"{profiles}/other.json": json.dumps({"characters": {"pmc": {"Encyclopedia": {OTHER_ITEM_ID: True}}}}),
            "BepInEx/config/plugin.cfg": "first",
        },
    )
    clean_repo_at(root)
    neighbour: dict[str, str | bytes] = {f"{MODS}/Neighbour/config.json": "default", SHARED: b"MZ\x00neighbour"}
    switch: dict[str, str | bytes] = {f"{MODS}/Switch/switch.js": "x"}
    for name, files in (("Neighbour", neighbour), ("Switch", switch)):
        services.install_from_archive(root, mod_archive(shop.work / "mods", name, "1.0.0", files))
    _play(root, f"{runtime}/user", "first")


def _play(root: Path, user: str, session: str) -> None:
    """Change what a session changes, without sptmod having seen any of it."""
    known = {MOD_ITEM_ID: True, OTHER_ITEM_ID: True}
    profile = {"info": {"session": session}, "characters": {"pmc": {"Encyclopedia": known}}}
    write_files(
        root,
        {
            f"{user}/profiles/abc.json": json.dumps(profile),
            f"{user}/profiles/second.json": json.dumps(profile),
            f"{user}/mods/Neighbour/config.json": f"edited in the {session} session",
            "BepInEx/config/plugin.cfg": f"edited in the {session} session",
        },
    )


def _with_cool_mod(shop: Workshop, *, updated: bool) -> None:
    """Prepare the folder with CoolMod in its first or, updated, its second release."""
    _inhabited(shop, shop.root)
    shop.shelf.install(shop.root, "CoolMod", "1.0.0", FIRST)
    if updated:
        shop.shelf.upgrade(shop.root, "CoolMod", "2.0.0", SECOND)
    write_files(shop.root, GENERATED)
    _play(shop.root, "SPT/user", "second")


def _forced_install(shop: Workshop) -> Operation:
    """Install a mod that also replaces a file of its neighbour."""
    _inhabited(shop, shop.root)
    archive = mod_archive(shop.work / "mods", "CoolMod", "1.0.0", {**FIRST, SHARED: "of CoolMod"})
    return lambda root: services.install_from_archive(root, archive, force=True)


def _forge_install(shop: Workshop) -> Operation:
    """Install a mod from the Forge that needs another one, which goes in first.

    Stopping between the two is allowed: the first one is then completely
    there, and the second one not at all.
    """
    _inhabited(shop, shop.root)
    names = ("Dep Mod", "Target Mod")
    archives = [
        mod_archive(shop.work / "mods", name, "1.0.0", {f"{MODS}/{name}/mod.js": "x", f"{PLUGINS}/{name}.dll": "MZ"})
        for name in names
    ]
    links = [f"https://dl.example/{archive.name.replace(' ', '-')}" for archive in archives]
    sizes = [mock_download(shop.shelf.router, *served) for served in zip(links, archives, strict=True)]
    client = seed_target(
        lambda: shop.shelf.client,
        shop.shelf.router,
        shop.shelf.db_path,
        mod_id=201,
        name=names[1],
        version="1.0.0",
        version_id=2010,
        link=links[1],
        content_length=sizes[1],
    )
    dependency = dep_node(
        mod_id=202, name=names[0], version="1.0.0", version_id=2020, link=links[0], content_length=sizes[0]
    )
    echo_dependencies(shop.shelf.router, [dependency])
    shop.halts.append(lambda root: services.install_from_archive(root, archives[0]))
    return lambda root: services.install_mod(root, names[1], "1.0.0", db_path=shop.shelf.db_path, client=client)


def _update(shop: Workshop) -> Operation:
    """Update a mod to a release that changes, drops and adds files."""
    _with_cool_mod(shop, updated=False)
    shop.shelf.publish("CoolMod", "2.0.0", SECOND)
    return lambda root: shop.shelf.update(root, "CoolMod")


def _update_with_edited_settings(shop: Workshop) -> Operation:
    """Update a mod whose settings the player edited, to a release with a new default."""
    _with_cool_mod(shop, updated=False)
    write_files(shop.root, {SETTINGS: "edited by the player"})
    shop.shelf.publish("CoolMod", "2.0.0", {**SECOND, SETTINGS: "new default"})
    return lambda root: shop.shelf.update(root, "CoolMod")


def _disable(shop: Workshop) -> Operation:
    """Disable an updated mod that also wrote files of its own."""
    _with_cool_mod(shop, updated=True)
    return lambda root: services.disable_mod(root, "CoolMod")


def _remove(shop: Workshop) -> Operation:
    """Remove an updated mod that also wrote files of its own, profiles untouched."""
    _with_cool_mod(shop, updated=True)
    return lambda root: services.remove_mod(root, "CoolMod", force=True)


def _remove_and_clean(shop: Workshop) -> Operation:
    """Remove a mod together with its content in two player profiles."""
    _with_cool_mod(shop, updated=False)
    return lambda root: services.remove_mod(root, "CoolMod", clean_profiles=True)


def _enable(shop: Workshop) -> Operation:
    """Enable a mod that was disabled in its second release."""
    _with_cool_mod(shop, updated=True)
    services.disable_mod(shop.root, "CoolMod")
    _play(shop.root, "SPT/user", "third")
    return lambda root: services.enable_mod(root, "CoolMod")


def _install_again(shop: Workshop) -> Operation:
    """Install a mod that was removed, whose player had files next to it."""
    _with_cool_mod(shop, updated=False)
    services.remove_mod(shop.root, "CoolMod", force=True)
    _play(shop.root, "SPT/user", "third")
    archive = mod_archive(shop.work / "mods", "CoolMod", "1.0.0", FIRST)
    return lambda root: services.install_from_archive(root, archive)


def _clean_profile(shop: Workshop) -> Operation:
    """Clean two player profiles of a mod that stays installed."""
    _with_cool_mod(shop, updated=False)
    return lambda root: services.clean_profile(root, "CoolMod")


def _local_rebuild(shop: Workshop) -> Operation:
    """Replace a locally built mod with its next build."""
    _inhabited(shop, shop.root)
    folder, store = shop.work / "project", shop.work / "sources.json"
    folder.mkdir()
    services.add_local_source(shop.root, folder, store_path=store)
    now = time.time()
    first = {f"{MODS}/CoolMod/mod.js": "1", f"{MODS}/CoolMod/old/dropped.txt": "1"}
    second = {f"{MODS}/CoolMod/mod.js": "2", f"{MODS}/CoolMod/new/added.txt": "2"}
    write_build(folder, "first.zip", version="1.0.0", files=first, mtime=now - 60)
    services.install_local_source(shop.root, folder, "CoolMod", store_path=store)
    write_build(folder, "second.zip", version="1.0.1", files=second, mtime=now)
    _play(shop.root, "SPT/user", "second")
    return lambda root: services.install_local_source(root, folder, "CoolMod", store_path=store)


def _spt_change(shop: Workshop) -> Operation:
    """Change SPT to a release that changes, drops and adds program files."""
    _inhabited(shop, shop.runtime_root)
    release = shop.make_archive(
        {
            "SPT_Runtime/SPT.Server.exe": build_synthetic_exe("4.1.1"),
            "SPT_Runtime/SPT_Data/configs/core.json": json.dumps({"compatibleTarkovVersion": "0.16.9.40743"}),
            "SPT_Runtime/SPT_Data/database/added.json": "only in 4.1.1",
            "BepInEx/core/BepInEx.dll": "new in 4.1.1",
            "winhttp.dll": "new in 4.1.1",
            "doorstop_config.ini": "new in 4.1.1",
        },
        "zip",
    )
    shop.releases.offer(release, version="4.1.1")
    return lambda root: services.apply_spt_release(root, "4.1.1", db_path=shop.shelf.db_path)


def _spt_undo(shop: Workshop) -> Operation:
    """Go back to the SPT version before the last change."""
    _spt_change(shop)(shop.runtime_root)
    _play(shop.runtime_root, "SPT_Runtime/user", "second")
    return services.revert_spt_update


SCENARIOS: dict[str, Callable[[Workshop], Operation]] = {
    "install": _forced_install,
    "forge-install": _forge_install,
    "update": _update,
    "update-edited-settings": _update_with_edited_settings,
    "disable": _disable,
    "remove": _remove,
    "remove-and-clean": _remove_and_clean,
    "enable": _enable,
    "install-again": _install_again,
    "clean-profile": _clean_profile,
    "local-rebuild": _local_rebuild,
    "spt-change": _spt_change,
    "spt-undo": _spt_undo,
}


def _prepared(shop: Workshop, name: str) -> Scenario:
    """Prepare the scenario ``name``, followed by the disabling of an unrelated mod."""
    operation = SCENARIOS[name](shop)
    template = shop.runtime_root if name.startswith("spt") else shop.root
    return Scenario(
        template=template,
        operation=operation,
        follow_up=lambda root: services.disable_mod(root, "Switch"),
        scratch=shop.work / "scratch",
        halts=shop.halts,
    )


@pytest.mark.parametrize("fault", list(Fault))
@pytest.mark.parametrize("name", list(SCENARIOS))
def test_a_fault_at_any_step_leaves_the_old_or_the_new_state(workshop: Workshop, name: str, fault: Fault) -> None:
    """No step leaves a mixed folder, a blocked folder or a false entry in the history.

    A problem names the step it happened at, so a failure can be repeated on
    its own.
    """
    assert problems_at_every_step(_prepared(workshop, name), fault) == []


@pytest.mark.parametrize(
    ("name", "there"),
    [("disable", False), ("remove", False), ("remove-and-clean", False), ("enable", True), ("install-again", True)],
)
def test_the_complete_states_hold_the_files_of_the_player(workshop: Workshop, name: str, there: bool) -> None:
    """The new state the faults are judged by has the generated files exactly while the mod is in.

    Without this, an operation that always loses them would count as whole at
    every step, because old and new are whatever the operation makes of them.
    """
    _, new = settled_states(_prepared(workshop, name))

    assert (new.files.keys() & GENERATED.keys() == GENERATED.keys()) is there
    assert bool(new.files.keys() & GENERATED.keys()) is there


@pytest.mark.parametrize("name", ["update", "disable", "enable", "spt-change"])
def test_settling_an_interrupted_operation_can_be_interrupted_itself(workshop: Workshop, name: str) -> None:
    """Killed halfway and killed again while settling, the folder still ends whole.

    A player whose machine dies twice in a row must not be worse off than one
    whose machine dies once.
    """
    assert problems_settling_twice(_prepared(workshop, name)) == []
