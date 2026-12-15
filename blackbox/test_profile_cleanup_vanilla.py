"""Cleaning up after mods that change content the game itself has.

Overriding a vanilla item, trader or quest means shipping an entry with its
ID. That ID is not the mod's, and everything the player owns hangs on it.
"""

import json
import shutil
from pathlib import Path

import pytest

from blackbox.archives import server_mod
from blackbox.errors import HarnessError
from blackbox.game import (
    DEFAULT_PROFILE_ID,
    VANILLA_ACHIEVEMENT,
    VANILLA_QUEST,
    VANILLA_RECIPE,
    VANILLA_ROUBLES,
    VANILLA_STASH_TEMPLATE,
    VANILLA_TRADER,
)
from blackbox.isolation import IsolatedEnvironment
from blackbox.json_values import as_object
from blackbox.known_bugs import known_bug
from blackbox.operations import Operations
from blackbox.played_profiles import Content, played_profile, remove
from blackbox.snapshot import assert_same_tree
from blackbox.stub_git import InterruptingGit

_OWN = Content(0)
_OVERRIDES = {
    "db/items/overrides.json": {item: {"_id": item} for item in (VANILLA_STASH_TEMPLATE, VANILLA_ROUBLES)},
    f"db/traders/{VANILLA_TRADER}/base.json": {"_id": VANILLA_TRADER, "nickname": "Better Prapor"},
    "db/quests/overrides.json": [{"_id": VANILLA_QUEST}],
    "db/hideout/overrides.json": {"recipes": [{"_id": VANILLA_RECIPE}]},
    "db/achievements/overrides.json": [{"id": VANILLA_ACHIEVEMENT}],
}


def _install(operations: Operations, directory: Path, files: dict[str, bytes], profile: bytes) -> None:
    """Install the mod ``Overhaul`` with ``files`` and let the only player have ``profile``."""
    game = operations.sptmod.game
    operations.install_archive(server_mod("Overhaul", files=files).write_archive(directory)).arranged()
    game.write({f"{game.layout.profiles}/{DEFAULT_PROFILE_ID}.json": profile})


def _overrides() -> dict[str, bytes]:
    return {path: json.dumps(document).encode() for path, document in _OVERRIDES.items()}


@known_bug("q78", "the overridden vanilla entries are planned for deletion and deleted from the profile")
@pytest.mark.parametrize(
    "path",
    [
        pytest.param(path, id=name)
        for path, name in zip(_OVERRIDES, ["items", "trader", "quest", "recipe", "achievement"], strict=True)
    ],
)
def test_a_cleanup_keeps_overridden_vanilla_content(managed: Operations, tmp_path: Path, path: str) -> None:
    """Clean a purely vanilla profile after a mod overriding one kind of vanilla content.

    Nothing in the profile comes from the mod, so nothing may change, and the
    plan has to say so.
    """
    sptmod = managed.sptmod
    _install(managed, tmp_path, {path: _overrides()[path]}, played_profile("Nikita", DEFAULT_PROFILE_ID))
    before = sptmod.game.tree()

    plan = as_object(sptmod.arrange_rpc("plan_profile_cleanup", mod_name="Overhaul"))
    sptmod.arrange_rpc("clean_profile", mod_name="Overhaul")

    sptmod.check(before, [("Overhaul", "1.0.0", "installed")], exact_modes=True)
    assert (plan["profiles"], plan["removals"]) == ([], [])


@known_bug("q78", "the removal is refused because the profile uses vanilla content")
def test_overrides_do_not_block_the_removal(managed: Operations, tmp_path: Path) -> None:
    """Remove a mod that only overrides vanilla content, without any cleanup.

    The game still has everything the profile uses, so there is no residue to
    decide about.
    """
    sptmod = managed.sptmod
    _install(managed, tmp_path, _overrides(), played_profile("Nikita", DEFAULT_PROFILE_ID))
    before = sptmod.game.tree()

    attempt = remove(managed, "Overhaul")

    attempt.expect_success()
    without_mod = before.without([f"{sptmod.game.layout.mods}/Overhaul"])
    sptmod.check(without_mod, [("Overhaul", "1.0.0", "removed")], exact_modes=True)


@known_bug("q78", "the vanilla stash, its contents, the trader and the quest go together with the mod's content")
def test_the_content_of_an_overhaul_goes_and_vanilla_stays(managed: Operations, tmp_path: Path) -> None:
    """Remove, with the cleanup, a mod that adds content and overrides vanilla content.

    The profile has to end up as if the player had never used what the mod
    added, with everything vanilla still there.
    """
    game = managed.sptmod.game
    played = played_profile("Nikita", DEFAULT_PROFILE_ID, _OWN)
    _install(managed, tmp_path, {**_OWN.database(), **_overrides()}, played)

    remove(managed, "Overhaul", clean_profiles=True).expect_success()

    profile = game.path(f"{game.layout.profiles}/{DEFAULT_PROFILE_ID}.json").read_bytes()
    assert profile == played_profile("Nikita", DEFAULT_PROFILE_ID)


@known_bug("q78", "the cleanup runs without knowing which IDs are vanilla")
def test_a_cleanup_without_the_vanilla_database_is_refused(managed: Operations, tmp_path: Path) -> None:
    """Lose SPT's own database, then ask for a cleanup.

    Without it nobody can tell the mod's content from the game's, and a
    refused cleanup is better than a guessed one.
    """
    sptmod, game = managed.sptmod, managed.sptmod.game
    _install(managed, tmp_path, _OWN.database(), played_profile("Nikita", DEFAULT_PROFILE_ID, _OWN))
    for file in game.path(f"{game.layout.runtime}/SPT_Data/database").rglob("*.json"):
        file.unlink()
    before = game.tree()

    attempt = sptmod.rpc("clean_profile", mod_name="Overhaul")

    assert_same_tree(before, game.tree(), exact_modes=True)
    assert not attempt.succeeded, attempt.describe()


# The rollback of spt-mod-manager-0o3 may make this pass before q78 is fixed, or be needed besides it.
@known_bug("q78", "the profile is cleaned first and stays cleaned when the removal cannot be recorded")
def test_a_refused_removal_leaves_the_profile_alone(
    managed: Operations, environment: IsolatedEnvironment, tmp_path: Path
) -> None:
    """Remove a mod with the cleanup while git refuses one step, for every step in turn.

    How many steps there are and which of them records the removal is up to
    sptmod, so the promise is checked after each: as long as the mod is still
    listed as installed, the profile still holds its content. A profile
    cleaned of a mod that stays has lost items for nothing.
    """
    sptmod, game = managed.sptmod, managed.sptmod.game
    played = played_profile("Nikita", DEFAULT_PROFILE_ID, _OWN)
    _install(managed, tmp_path, _OWN.database(), played)
    sptmod.arrange_rpc("snapshot")
    saved = tmp_path / "saved"
    shutil.copytree(game.root, saved)
    git = InterruptingGit(tmp_path / "git", environment)
    git.count_steps()
    remove(managed, "Overhaul", clean_profiles=True).arranged()

    profiles: dict[str, bytes] = {}
    for number, step in enumerate(git.steps(), start=1):
        shutil.rmtree(game.root)
        shutil.copytree(saved, game.root)
        git.refuse(number)
        remove(managed, "Overhaul", clean_profiles=True)
        git.require_reached()
        if ("Overhaul", "1.0.0", "installed") in sptmod.mods():
            profile = game.path(f"{game.layout.profiles}/{DEFAULT_PROFILE_ID}.json")
            profiles[f"{number} {step}"] = profile.read_bytes()

    if not profiles:
        raise HarnessError("no refused step kept the mod installed")
    cleaned = [step for step, profile in profiles.items() if profile != played]
    assert not cleaned, f"the mod is still installed, but the profile was cleaned; refused step: {cleaned}"
