"""Hideout recipes a mod stores under their ID, taken out of the player profiles.

SPT and its mods write recipes as a list or as an object with the ID as the
key. The second form names the recipe nowhere else, so a cleanup that reads
only the entries leaves the productions and the unlocks of a removed mod in the
profile, where the server trips over them.
"""

import json
from pathlib import Path

import pytest

from conftest import clean_repo_at
from fixture_types import JsonDict, MakeArchive
from game_sequences import MODS, PROFILE, write_files
from spt_database import VANILLA_RECIPE, write_vanilla_database
from sptmod.core import services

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
