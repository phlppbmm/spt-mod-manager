"""Content IDs of a mod that are hard to come by, and the player profiles.

SPT and its mods write recipes as a list or as an object with the ID as the
key. The second form names the recipe nowhere else, so a cleanup that reads
only the entries leaves the productions and the unlocks of a removed mod in the
profile, where the server trips over them. The other cases are a mod whose
data cannot be read any more and one the history knows only as removed.
"""

import json
from pathlib import Path

import pytest

from conftest import clean_repo_at
from fixture_types import InstallCommit, JsonDict, MakeArchive
from game_sequences import MODS, PROFILE, capture, git, write_files
from spt_database import VANILLA_RECIPE, write_vanilla_database
from sptmod.core import services
from sptmod.core.errors import GitError
from sptmod.core.repo import Repo

MOD = "Workbench"
MOD_RECIPE = "67499d4ec5f3b3be7a4e0f62"


def _profile(*recipes: str) -> JsonDict:
    """Return a profile producing and having unlocked ``recipes``."""
    return {
        "characters": {
            "pmc": {
                "Hideout": {"Production": {recipe: {"Progress": 3} for recipe in recipes}},
                "UnlockedInfo": {"unlockedProductionRecipe": list(recipes)},
            }
        }
    }


@pytest.mark.parametrize("entry", [{}, {"areaType": 10}], ids=["empty-entry", "entry-without-id"])
@pytest.mark.parametrize("file", ["hideout/production.json", "hideout/recipes/added.json"], ids=["one-file", "folder"])
def test_recipes_stored_by_their_id_are_cleaned_and_vanilla_ones_stay(
    fake_game_dir: Path, make_archive: MakeArchive, file: str, entry: JsonDict
) -> None:
    """Only the mod's recipe goes, also where the mod changes one of SPT's own.

    The cleanup names the recipe it removed and has nothing left over that it
    could not place.
    """
    write_vanilla_database(fake_game_dir)
    write_files(fake_game_dir, {PROFILE: json.dumps(_profile(MOD_RECIPE, VANILLA_RECIPE))})
    clean_repo_at(fake_game_dir)
    files = {
        f"{MODS}/{MOD}/package.json": json.dumps({"name": MOD, "version": "1.0.0", "author": "Acme"}),
        f"{MODS}/{MOD}/db/{file}": json.dumps({MOD_RECIPE: entry, VANILLA_RECIPE: entry}),
    }
    services.install_from_archive(fake_game_dir, make_archive(files, "zip"))

    result = services.clean_profile(fake_game_dir, MOD)

    assert json.loads((fake_game_dir / PROFILE).read_bytes()) == _profile(VANILLA_RECIPE)
    assert {identifier for residue in result.removed for identifier in residue.ids} == {MOD_RECIPE}
    assert not result.untouched


def test_a_cleanup_stops_when_the_recorded_data_of_the_mod_is_damaged(
    clean_repo: Repo, install_commit: InstallCommit
) -> None:
    """Without all IDs of the mod the profiles are left alone.

    A disk error took one recorded file. Passing over it would clean a part and
    report the profile as free of the mod.
    """
    root = clean_repo.path
    database = f"{MODS}/{MOD}/db/hideout/production.json"
    install_commit(clean_repo, MOD, mod_type="server", files={database: json.dumps([{"_id": MOD_RECIPE}])})
    write_files(root, {PROFILE: json.dumps(_profile(MOD_RECIPE))})
    services.snapshot(root)
    before = capture(root)
    recorded = git(root, "rev-parse", f"HEAD:{database}").strip()
    (root / ".git/objects" / recorded[:2] / recorded[2:]).unlink()

    with pytest.raises(GitError):
        services.clean_profile(root, MOD)

    assert not capture(root).differences(before)


def test_a_mod_the_history_knows_only_as_removed_has_no_content(
    clean_repo: Repo, install_commit: InstallCommit
) -> None:
    """A record written by hand, without the mod ever being there, cleans nothing.

    There is no state in which the mod was active to read its content from, and
    the player's recipes must not be put down to it.
    """
    install_commit(clean_repo, MOD, mod_type="server", state="removed", files={f"{MODS}/{MOD}/note.txt": "x"})
    write_files(clean_repo.path, {PROFILE: json.dumps(_profile(MOD_RECIPE))})

    plan = services.plan_profile_cleanup(clean_repo.path, MOD)

    assert (plan.profiles, plan.removals, plan.untouched) == ([], [], [])


def test_a_cleaned_profile_keeps_its_permissions(
    clean_repo: Repo, install_commit: InstallCommit
) -> None:
    """A profile everybody could read before the cleanup is readable afterwards.

    The server may run under another account than sptmod, and a profile only
    its owner can open is one the game no longer loads.
    """
    database = f"{MODS}/{MOD}/db/hideout/production.json"
    install_commit(clean_repo, MOD, mod_type="server", files={database: json.dumps([{"_id": MOD_RECIPE}])})
    profile = clean_repo.path / PROFILE
    profile.write_text(json.dumps(_profile(MOD_RECIPE)), encoding="utf-8")
    profile.chmod(0o644)

    result = services.clean_profile(clean_repo.path, MOD)

    assert result.profiles == [profile.stem]
    assert profile.stat().st_mode & 0o777 == 0o644
