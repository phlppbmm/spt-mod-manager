"""Taking a mod's content out of the player profiles, with and without removing the mod.

Planning, and cleaning without a removal, exist through RPC only.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest

from blackbox.archives import client_mod
from blackbox.driver import Sptmod
from blackbox.forge import FakeForge
from blackbox.game import GameFolder
from blackbox.json_values import Json, as_list, as_object, as_text
from blackbox.known_bugs import known_bug
from blackbox.operations import Operations, Refusal
from blackbox.played_profiles import PROFILE_RESIDUE, Content, played_profile, remove
from blackbox.snapshot import Tree

_GEAR, _QUESTS = Content(0), Content(1)

_BOTH = "68a1f0c2d4e5b6a7c8d9e001"
_GEAR_ONLY = "68a1f0c2d4e5b6a7c8d9e002"
_QUESTS_ONLY = "68a1f0c2d4e5b6a7c8d9e003"
_VANILLA = "68a1f0c2d4e5b6a7c8d9e004"
_PRETTY = "68a1f0c2d4e5b6a7c8d9e005"

# Every profile as it is while both mods are installed. One has been formatted
# by hand; nothing needs cleaning there, so not even its white space may change.
_PROFILES = {
    _BOTH: played_profile("Никита", _BOTH, _GEAR, _QUESTS, mentions=[_GEAR.unplaced]),
    _GEAR_ONLY: played_profile("Gear", _GEAR_ONLY, _GEAR),
    _QUESTS_ONLY: played_profile("Quests", _QUESTS_ONLY, _QUESTS),
    _VANILLA: played_profile("Vanilla", _VANILLA),
    _PRETTY: b'{\r\n\t"info": {"id": "68a1f0c2d4e5b6a7c8d9e005"},\r\n\t"characters": {}\r\n}\r\n',
}
# The two that use the gear mod, as they have to be without it.
_CLEANED = {
    _BOTH: played_profile("Никита", _BOTH, _QUESTS, mentions=[_GEAR.unplaced]),
    _GEAR_ONLY: played_profile("Gear", _GEAR_ONLY),
}
_GEAR_PLACES = {
    (profile, character, category): ids
    for profile in _CLEANED
    for (character, category), ids in _GEAR.places().items()
}
_INSTALLED = [("Gear", "1.0.0", "installed"), ("Looter", "1.0.0", "installed"), ("Quests", "1.0.0", "installed")]


def _profiles(game: GameFolder, contents: Mapping[str, bytes]) -> dict[str, bytes]:
    """Key profile contents by the game-relative path of their file."""
    return {f"{game.layout.profiles}/{profile}.json": content for profile, content in contents.items()}


def _places(entries: Json) -> dict[tuple[str, str, str], set[str]]:
    """Return reported residue as IDs per profile, character and category."""
    residues = [as_object(entry) for entry in as_list(entries)]
    return {
        (as_text(found["profile"]), as_text(found["character"]), as_text(found["category"])): {
            as_text(content_id) for content_id in as_list(found["ids"])
        }
        for found in residues
    }


def _backups(game: GameFolder, before: Tree, after: Tree, cleaned: Iterable[str]) -> dict[str, bytes]:
    """Return the backups made between two states, asserting one copy per cleaned profile.

    They lie where the game keeps its own, in a folder named by the time, and
    hold exactly the bytes from before the cleanup.
    """
    added = {path: after.entries[path].content for path in after.entries.keys() - before.entries.keys()}
    pattern = re.compile(
        rf"{re.escape(game.layout.profiles)}/backups/\d{{4}}-\d\d-\d\d_\d\d-\d\d-\d\d/(?P<profile>\w+)\.json"
    )
    found = {match["profile"]: added[path] for path in added if (match := pattern.fullmatch(path))}
    assert found == {profile: _PROFILES[profile] for profile in cleaned}
    return added


@dataclass(frozen=True)
class Scene:
    """A game with three mods and five profiles, one mod being used by two of them."""

    operations: Operations
    tree: Tree

    @property
    def sptmod(self) -> Sptmod:
        """The binary bound to the game."""
        return self.operations.sptmod


@pytest.fixture
def scene(managed: Operations, tmp_path: Path) -> Scene:
    """Install the mods, then let the players use them; nothing is recorded yet."""
    game = managed.sptmod.game
    for mod in (_GEAR.mod("Gear"), _QUESTS.mod("Quests")):
        managed.install_archive(mod.write_archive(tmp_path)).arranged()
    managed.install_archive(client_mod("Looter").write_archive(tmp_path), version="1.0.0").arranged()
    game.write(_profiles(game, _PROFILES))
    return Scene(managed, game.tree())


def test_a_cleanup_does_what_its_plan_says(scene: Scene) -> None:
    """Plan a cleanup, run it, and plan again.

    The plan changes nothing and names every place the mod is used in. The
    cleanup reports the same, leaves each profile as if the mod had never been
    used, backs up the two it changed and touches no other file. The content
    of the other mod, vanilla content and the ID nobody can place stay. The
    mod itself stays installed, and a second cleanup finds nothing.
    """
    sptmod, game = scene.sptmod, scene.sptmod.game

    plan = as_object(sptmod.arrange_rpc("plan_profile_cleanup", mod_name="gear"))

    assert _places(plan["removals"]) == _GEAR_PLACES
    assert plan["profiles"] == [_BOTH, _GEAR_ONLY]
    untouched = [as_object(entry)["residue"] for entry in as_list(plan["untouched"])]
    assert _places(untouched) == {(_BOTH, "", "string"): {_GEAR.unplaced}}
    assert not scene.tree.differences(game.tree(), exact_modes=True)

    done = as_object(sptmod.rpc("clean_profile", mod_name="gear").data)

    assert done["removed"] == plan["removals"]
    assert [done[name] for name in ("mod", "profiles", "untouched", "warnings")] == [
        plan[name] for name in ("mod", "profiles", "untouched", "warnings")
    ]
    backups = _backups(game, scene.tree, game.tree(), _CLEANED)
    assert sorted(as_text(path) for path in as_list(done["backups"])) == sorted(backups)
    cleaned = scene.tree.with_files({**_profiles(game, _CLEANED), **backups})
    sptmod.check(cleaned, _INSTALLED)

    again = as_object(sptmod.rpc("clean_profile", mod_name="Gear").data)
    assert (again["removed"], again["profiles"], again["backups"]) == ([], [], [])
    sptmod.check(cleaned, _INSTALLED)


def test_only_the_chosen_profile_is_cleaned(scene: Scene) -> None:
    """Clean one of two affected profiles, after naming one that does not exist.

    The wrong name is refused before anything changes, even next to a right
    one. The profile not chosen keeps the content of the mod.
    """
    sptmod, game = scene.sptmod, scene.sptmod.game

    unknown = sptmod.rpc("clean_profile", mod_name="Gear", profiles=[_GEAR_ONLY, "nobody"])
    assert unknown.error.code == "INVALID_PATH"
    sptmod.check(scene.tree, _INSTALLED, exact_modes=True)

    done = as_object(sptmod.rpc("clean_profile", mod_name="Gear", profiles=[_GEAR_ONLY]).data)

    assert done["profiles"] == [_GEAR_ONLY]
    backups = _backups(game, scene.tree, game.tree(), [_GEAR_ONLY])
    changed = _profiles(game, {_GEAR_ONLY: _CLEANED[_GEAR_ONLY]})
    sptmod.check(scene.tree.with_files({**changed, **backups}), _INSTALLED)


def test_removal_over_residue_needs_a_decision(scene: Scene) -> None:
    """Remove a mod two profiles use: plainly, then with the cleanup.

    The plain removal is refused and changes nothing, because the profiles
    would not load any more. With the cleanup the mod goes, and only its
    content goes with it.
    """
    sptmod, game = scene.sptmod, scene.sptmod.game

    refused = remove(scene.operations, "Gear")
    refused.expect_refusal(PROFILE_RESIDUE)
    assert _BOTH in refused.report and _GEAR_ONLY in refused.report
    sptmod.check(scene.tree, _INSTALLED, exact_modes=True)

    remove(scene.operations, "Gear", clean_profiles=True).expect_success()

    backups = _backups(game, scene.tree, game.tree(), _CLEANED)
    without_mod = scene.tree.without([f"{game.layout.mods}/Gear"])
    cleaned = without_mod.with_files({**_profiles(game, _CLEANED), **backups})
    sptmod.check(cleaned, [("Gear", "1.0.0", "removed"), *_INSTALLED[1:]])


def test_removal_without_cleanup_leaves_every_profile_alone(scene: Scene) -> None:
    """Remove a mod nobody uses, then one that is used by force, then clean up after all.

    The first needs no decision. Forcing the second leaves the profiles as
    they are, byte for byte, and the content can still be cleaned later,
    although the mod is gone.
    """
    sptmod, game = scene.sptmod, scene.sptmod.game
    scene.operations.remove("Looter").expect_success()
    remove(scene.operations, "Gear", force=True).expect_success()

    rest = scene.tree.without(["BepInEx/plugins/Looter", f"{game.layout.mods}/Gear"])
    mods = [("Gear", "1.0.0", "removed"), ("Looter", "1.0.0", "removed"), ("Quests", "1.0.0", "installed")]
    sptmod.check(rest, mods, exact_modes=True)

    assert sptmod.rpc("clean_profile", mod_name="Gear").succeeded
    backups = _backups(game, rest, game.tree(), _CLEANED)
    sptmod.check(rest.with_files({**_profiles(game, _CLEANED), **backups}), mods)


def test_the_check_names_every_mod_in_use(scene: Scene) -> None:
    """Ask which mods the profiles use, through RPC and CLI.

    Both used mods are listed with their places and the unused one is not;
    asking changes nothing.
    """
    sptmod = scene.sptmod

    residues = as_object(as_object(sptmod.rpc("check_profiles").data)["residues"])
    printed = sptmod.cli("check")

    assert set(residues) == {"Gear", "Quests"}
    assert _places(residues["Gear"]) == _GEAR_PLACES | {(_BOTH, "", "string"): {_GEAR.unplaced}}
    assert {profile for profile, _, _ in _places(residues["Quests"])} == {_BOTH, _QUESTS_ONLY}
    assert printed.exit_code == 0, printed.describe()
    assert {_BOTH, _GEAR_ONLY, _QUESTS_ONLY} <= set(re.findall(r"\w+", printed.output))
    assert "Looter" not in printed.output
    assert not scene.tree.differences(sptmod.game.tree(), exact_modes=True)


def test_an_unreadable_profile_is_skipped_and_named(scene: Scene) -> None:
    """Break one profile and clean the others.

    A damaged file is no reason to leave the others alone, but the player has
    to learn that it was not cleaned, and it must stay as it is.
    """
    sptmod, game = scene.sptmod, scene.sptmod.game
    broken = _profiles(game, {_QUESTS_ONLY: _PROFILES[_BOTH][:-40]})
    game.write(broken)
    before = scene.tree.with_files(broken)

    done = as_object(sptmod.rpc("clean_profile", mod_name="Gear").data)

    assert any(_QUESTS_ONLY in as_text(warning) for warning in as_list(done["warnings"]))
    backups = _backups(game, before, game.tree(), _CLEANED)
    sptmod.check(before.with_files({**_profiles(game, _CLEANED), **backups}), _INSTALLED)


@known_bug("j1t", "only the files the update changed are searched for IDs, so the content stays in the profile")
def test_an_updated_mod_is_cleaned_completely(managed: Operations, forge: FakeForge) -> None:
    """Update a mod whose new version keeps its database, then remove it with the cleanup.

    The IDs come from everything the mod has installed, not just from what its
    last update happened to change.
    """
    sptmod, game = managed.sptmod, managed.sptmod.game
    listing, first = forge.publish_mod("Gear"), _GEAR.mod("Gear")
    forge.publish_version(listing, "1.0.0", first.archive())
    sptmod.arrange_rpc("sync_catalog")
    managed.install_from_forge("Gear").arranged()
    forge.publish_version(listing, "1.1.0", first.evolve("1.1.0", write={first.server("new.txt"): b"new"}).archive())
    managed.update("Gear").arranged()
    game.write(_profiles(game, {_GEAR_ONLY: _PROFILES[_GEAR_ONLY]}))

    remove(managed, "Gear", clean_profiles=True).expect_success()

    profile = game.path(f"{game.layout.profiles}/{_GEAR_ONLY}.json").read_bytes()
    assert profile == _CLEANED[_GEAR_ONLY]
    assert ("Gear", "1.1.0", "removed") in sptmod.mods()


def test_cleaning_after_an_unknown_mod_is_refused(scene: Scene) -> None:
    """Name a mod that was never installed, for the plan, the cleanup and the removal."""
    sptmod = scene.sptmod
    for function in ("plan_profile_cleanup", "clean_profile"):
        assert sptmod.rpc(function, mod_name="Nothing").error.code == "MOD_NOT_FOUND"
    remove(scene.operations, "Nothing", clean_profiles=True).expect_refusal(Refusal(11, "MOD_NOT_FOUND"))
    sptmod.check(scene.tree, _INSTALLED, exact_modes=True)
