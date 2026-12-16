"""Taking a mod out of the player profiles never takes SPT's own content along.

Mods change vanilla items, traders and quests by shipping entries under SPT's
own IDs. Those IDs are not the mod's: the stash itself is one of them, so a
cleanup that takes them for mod content empties the stash and wipes trader
standing. What is vanilla comes from SPT's own database in the game folder.

``_profile`` builds the same profile with and without the content a mod added,
so the profile without it is exactly what a cleanup has to leave.

These already held and guard against regressions: content of a mod without any
vanilla ID, a mod without any content ID, and the removal without a cleanup in
a folder whose database is missing.
"""

import contextlib
import json
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from conftest import clean_repo_at, invoke_rpc
from fixture_types import JsonDict, MakeArchive
from game_sequences import Files, capture, write_files
from spt_database import (
    FOLDER_ONLY_TRADER,
    STASH_TEMPLATE,
    VANILLA_ACHIEVEMENT,
    VANILLA_ITEM,
    VANILLA_PRESET,
    VANILLA_QUEST,
    VANILLA_RECIPE,
    VANILLA_TRADER,
    write_vanilla_database,
)
from sptmod.cli import app
from sptmod.core import services
from sptmod.core.errors import ConflictError, GitError, ProfileResidueError, SptmodError

MOD = "Overhaul"
MOD_ITEM = "6740987b89d5e1ddc603f4f0"
MOD_TRADER = "6748adca5c70634fa4bec1c4"
MOD_QUEST = "674dbf593bee1152d407f005"
MOD_RECIPE = "67499d4ec5f3b3be7a4e0f62"
MOD_ACHIEVEMENT = "674d6121c09f69dfb201a888"
SHARED_DLL = "BepInEx/plugins/shared.dll"
MOD_IDS = {MOD_ITEM, MOD_TRADER, MOD_QUEST, MOD_RECIPE, MOD_ACHIEVEMENT}

# One entry per kind of vanilla content a mod can change, as db files below its
# folder.
OVERRIDES: dict[str, dict[str, object]] = {
    "stash-template": {"templates/items.json": {STASH_TEMPLATE: {"_id": STASH_TEMPLATE, "_props": {}}}},
    "item": {"items/money.json": {"_id": VANILLA_ITEM}},
    "trader": {f"traders/{VANILLA_TRADER}/base.json": {"_id": VANILLA_TRADER}},
    "trader-known-by-folder": {f"traders/{FOLDER_ONLY_TRADER}/assort.json": {}},
    "quest": {"quests/quests.json": [{"_id": VANILLA_QUEST}]},
    "recipe": {"hideout/production.json": {"recipes": [{"_id": VANILLA_RECIPE}]}},
    "achievement": {"templates/achievements.json": [{"id": VANILLA_ACHIEVEMENT}]},
    "globals-preset": {"globals/presets.json": {VANILLA_PRESET: {"_id": VANILLA_PRESET}}},
}
EVERY_OVERRIDE: dict[str, object] = {path: data for files in OVERRIDES.values() for path, data in files.items()}

# What the mod really adds, next to the overrides where a file holds both.
ADDITIONS: dict[str, object] = {
    "items/added.json": {MOD_ITEM: {"_id": MOD_ITEM}},
    f"traders/{MOD_TRADER}/base.json": {"_id": MOD_TRADER},
    "quests/added.json": [{"_id": MOD_QUEST}, {"_id": VANILLA_QUEST}],
    "hideout/added.json": [{"_id": MOD_RECIPE}, {"_id": VANILLA_RECIPE}],
    "achievements/added.json": [{"id": MOD_ACHIEVEMENT}, {"id": VANILLA_ACHIEVEMENT}],
}

type Damage = Callable[[Path], None]

LAYOUTS = pytest.mark.parametrize("runtime", ["SPT", "SPT_Runtime"])


def _profile(*, modded: bool) -> JsonDict:
    """Return a player profile, with or without the content the mod added.

    Vanilla entries are in every place a cleanup looks at, the stash root and
    an ID in a place no cleanup knows included.
    """
    stash: JsonDict = {"_id": "stash", "_tpl": STASH_TEMPLATE}
    money: JsonDict = {"_id": "money", "_tpl": VANILLA_ITEM, "parentId": "stash", "slotId": "hideout"}
    profile: JsonDict = {
        "characters": {
            "pmc": {
                "Inventory": {"items": [stash, money], "favoriteItems": ["money"]},
                "Encyclopedia": {VANILLA_ITEM: True},
                "WishList": {VANILLA_ITEM: 1},
                "TradersInfo": {VANILLA_TRADER: {"standing": 4.2}, FOLDER_ONLY_TRADER: {"standing": 1.1}},
                "Quests": [{"qid": VANILLA_QUEST, "status": 4}],
                "TaskConditionCounters": {"counter": {"sourceId": VANILLA_QUEST}},
                "RepeatableQuests": [{"activeQuests": [{"_id": "daily", "traderId": VANILLA_TRADER}]}],
                "Hideout": {
                    "Production": {VANILLA_RECIPE: {"recipeId": VANILLA_RECIPE}},
                    "Areas": [
                        {
                            "slots": [
                                {"locationIndex": 0, "items": [{"_id": "fuel", "_tpl": VANILLA_ITEM}]},
                                {"locationIndex": 1},
                            ]
                        }
                    ],
                },
                "UnlockedInfo": {"unlockedProductionRecipe": [VANILLA_RECIPE]},
                "InsuredItems": [{"tid": VANILLA_TRADER, "itemId": "money"}],
                "Achievements": {VANILLA_ACHIEVEMENT: 1700000000},
                "Stats": {"favouritePreset": VANILLA_PRESET},
            },
            "scav": {"Inventory": {"items": [stash, money]}},
        },
        "traderPurchases": {VANILLA_TRADER: {"a": 1}},
        "insurance": [{"traderId": VANILLA_TRADER, "items": [{"_id": "returned", "_tpl": VANILLA_ITEM}]}],
        "dialogues": {VANILLA_TRADER: {"messages": [{"templateId": f"{VANILLA_QUEST} success"}]}},
        "userbuilds": {"weaponBuilds": [{"Id": "vanilla", "Items": [{"_tpl": VANILLA_ITEM}]}]},
    }
    if modded:
        _add_mod_content(profile)
    return profile


def _add_mod_content(profile: JsonDict) -> None:
    """Put an entry of the mod next to the vanilla ones, a vanilla item inside its own included."""
    pmc = profile["characters"]["pmc"]
    pmc["Inventory"]["items"] += [
        {"_id": "gadget", "_tpl": MOD_ITEM, "parentId": "stash", "slotId": "hideout"},
        {"_id": "in-gadget", "_tpl": VANILLA_ITEM, "parentId": "gadget", "slotId": "main"},
    ]
    pmc["Inventory"]["favoriteItems"].append("gadget")
    pmc["Encyclopedia"][MOD_ITEM] = True
    pmc["WishList"][MOD_ITEM] = 2
    pmc["TradersInfo"][MOD_TRADER] = {"standing": 0.2}
    pmc["Quests"].append({"qid": MOD_QUEST, "status": 2})
    pmc["TaskConditionCounters"]["mod-counter"] = {"sourceId": MOD_QUEST}
    pmc["RepeatableQuests"][0]["activeQuests"].append({"_id": "mod-daily", "traderId": MOD_TRADER})
    pmc["Hideout"]["Production"][MOD_RECIPE] = {"recipeId": MOD_RECIPE}
    pmc["Hideout"]["Areas"][0]["slots"][1]["items"] = [{"_id": "part", "_tpl": MOD_ITEM}]
    pmc["UnlockedInfo"]["unlockedProductionRecipe"].append(MOD_RECIPE)
    pmc["InsuredItems"].append({"tid": VANILLA_TRADER, "itemId": "gadget"})
    pmc["Achievements"][MOD_ACHIEVEMENT] = 1700000001
    profile["traderPurchases"][MOD_TRADER] = {"b": 1}
    profile["dialogues"][MOD_TRADER] = {"messages": []}
    profile["userbuilds"]["weaponBuilds"].append({"Id": "modded", "Items": [{"_tpl": MOD_ITEM}]})


def _mod_files(runtime: str, database: dict[str, object], name: str = MOD) -> dict[str, str]:
    """Return the files of a server mod with the db files ``database``."""
    folder = f"{runtime}/user/mods/{name}"
    return {
        f"{folder}/package.json": json.dumps({"name": name, "version": "1.0.0", "author": "Acme"}),
        **{f"{folder}/db/{path}": json.dumps(data) for path, data in database.items()},
    }


def _database(root: Path) -> Path:
    """Return the folder of SPT's own database."""
    runtime = "SPT_Runtime" if (root / "SPT_Runtime").is_dir() else "SPT"
    return root / runtime / "SPT_Data/database"


class Game:
    """Synthetic game folders holding profiles, SPT's database and one mod."""

    def __init__(self, root: Path, make_archive: MakeArchive) -> None:
        """Use ``root`` for the folder, which must not exist yet."""
        self.root = root
        self._make_archive = make_archive

    def build(
        self,
        mod_database: dict[str, object],
        *,
        runtime: str = "SPT",
        modded: bool = False,
        damage: Damage | None = None,
        client_files: Files | None = None,
    ) -> Path:
        """Set the folder up and install the mod; return the profile.

        ``client_files`` are shipped by the mod besides its server part.
        ``damage`` changes SPT's database before anything is recorded, so the
        damage itself is no pending change.
        """
        profile = f"{runtime}/user/profiles/player.json"
        write_files(self.root, {profile: json.dumps(_profile(modded=modded), indent=1)})
        for folder in (f"{runtime}/user/mods", f"{runtime}/user/profiles/backups", "BepInEx/plugins"):
            (self.root / folder).mkdir(parents=True)
        write_vanilla_database(self.root, runtime)
        if damage is not None:
            damage(_database(self.root))
        clean_repo_at(self.root)
        self.install({**_mod_files(runtime, mod_database), **(client_files or {})})
        return self.root / profile

    def install(self, files: Files, *, force: bool = False) -> None:
        """Install ``files`` as the archive of one mod."""
        services.install_from_archive(self.root, self._make_archive(files, "zip"), force=force)

    def backups(self) -> list[Path]:
        """Return the copies of profiles in the game's own backups folder."""
        return [path for path in self.root.glob("SPT*/user/profiles/backups/**/*") if path.is_file()]


@pytest.fixture
def game(tmp_path: Path, make_archive: MakeArchive) -> Game:
    """A game folder the test builds with the mod it needs."""
    return Game(tmp_path / "game", make_archive)


def _clean_by_service(root: Path) -> None:
    """Clean the profiles through the service."""
    services.clean_profile(root, MOD)


def _clean_by_rpc(root: Path) -> None:
    """Clean the profiles the way the desktop app does."""
    exit_code, lines = invoke_rpc("clean_profile", {"path": str(root), "mod_name": MOD})
    assert exit_code == 0, lines


def _remove_and_clean_by_service(root: Path) -> None:
    """Remove the mod together with its profile content through the service."""
    services.remove_mod(root, MOD, clean_profiles=True)


def _remove_and_clean_by_rpc(root: Path) -> None:
    """Remove the mod together with its profile content the way the desktop app does."""
    exit_code, lines = invoke_rpc("remove_mod", {"path": str(root), "name": MOD, "clean_profiles": True})
    assert exit_code == 0, lines


def _remove_and_clean_by_cli(root: Path) -> None:
    """Run ``sptmod remove --clean-profiles`` in the game folder."""
    with contextlib.chdir(root):
        result = CliRunner().invoke(app, ["remove", MOD, "--clean-profiles", "--yes"])
    assert result.exit_code == 0, result.output


def _clean_after_the_removal(root: Path) -> None:
    """Remove the mod first and clean the profiles of it afterwards."""
    services.remove_mod(root, MOD, force=True)
    services.clean_profile(root, MOD)


CLEANUPS = pytest.mark.parametrize(
    "clean",
    [
        _clean_by_service,
        _clean_by_rpc,
        _remove_and_clean_by_service,
        _remove_and_clean_by_rpc,
        _remove_and_clean_by_cli,
        _clean_after_the_removal,
    ],
    ids=["clean", "clean-rpc", "remove", "remove-rpc", "remove-cli", "clean-after-remove"],
)


# --- vanilla content stays --------------------------------------------------------


@pytest.mark.parametrize("override", OVERRIDES.values(), ids=OVERRIDES.keys())
def test_cleanup_keeps_each_kind_of_vanilla_content_a_mod_changes(game: Game, override: dict[str, object]) -> None:
    """A profile holding only vanilla content is not touched at all, not even copied."""
    profile = game.build(override)
    before = profile.read_bytes()
    history = capture(game.root).history

    result = services.clean_profile(game.root, MOD)

    assert profile.read_bytes() == before
    assert (result.profiles, result.removed, result.untouched) == ([], [], [])
    assert game.backups() == []
    assert capture(game.root).history == history


@CLEANUPS
@LAYOUTS
def test_cleanup_takes_only_what_the_mod_added(game: Game, clean: Callable[[Path], None], runtime: str) -> None:
    """Of a mod that changes vanilla content and adds its own, only the latter goes.

    The expected profile is the one built without the mod's content: stash,
    money, trader standing, quests, recipes and achievements of SPT are there,
    and nothing of the mod is.
    """
    profile = game.build({**EVERY_OVERRIDE, **ADDITIONS}, runtime=runtime, modded=True)

    clean(game.root)

    assert json.loads(profile.read_bytes()) == _profile(modded=False)
    assert [backup.name for backup in game.backups()] == ["player.json"]


def test_cleanup_of_a_mod_that_only_adds_content_is_complete(game: Game) -> None:
    """Guards that telling vanilla content apart spares nothing of the mod itself."""
    added: dict[str, object] = {
        "items/added.json": {MOD_ITEM: {}},
        f"traders/{MOD_TRADER}/base.json": {},
        "quests/added.json": [{"_id": MOD_QUEST}],
        "hideout/added.json": [{"_id": MOD_RECIPE}],
        "achievements/added.json": [{"id": MOD_ACHIEVEMENT}],
    }
    profile = game.build(added, modded=True)

    services.clean_profile(game.root, MOD)

    assert json.loads(profile.read_bytes()) == _profile(modded=False)


@pytest.mark.parametrize("entry", [{}, {"name": "as the mod calls it"}], ids=["empty-entry", "entry-without-id"])
def test_quests_and_achievements_stored_by_their_id_are_told_apart_too(game: Game, entry: dict[str, str]) -> None:
    """Mods store both as a list or, like SPT itself, as an object with the ID as the key.

    In the second form the entries need not repeat the ID. The mod's own go
    with the cleanup, the vanilla ones it changes stay.
    """
    by_id: dict[str, object] = {
        **ADDITIONS,
        "quests/added.json": {MOD_QUEST: entry, VANILLA_QUEST: entry},
        "achievements/added.json": {MOD_ACHIEVEMENT: entry, VANILLA_ACHIEVEMENT: entry},
    }
    profile = game.build(by_id, modded=True)

    result = services.clean_profile(game.root, MOD)

    assert json.loads(profile.read_bytes()) == _profile(modded=False)
    assert not result.untouched


@LAYOUTS
def test_the_plan_lists_only_what_the_mod_added(game: Game, runtime: str) -> None:
    """The plan names the mod's own content, no vanilla ID, and changes nothing."""
    game.build({**EVERY_OVERRIDE, **ADDITIONS}, runtime=runtime, modded=True)
    before = capture(game.root)

    plan = services.plan_profile_cleanup(game.root, MOD)

    # An insured item is named by its own ID in the inventory.
    assert {found for removal in plan.removals for found in removal.ids} == MOD_IDS | {"gadget"}
    assert not plan.untouched
    assert capture(game.root).differences(before) == []


# --- removal without a cleanup ------------------------------------------------------


@pytest.mark.parametrize(
    "database", [EVERY_OVERRIDE, {**EVERY_OVERRIDE, **ADDITIONS}], ids=["only-overrides", "overrides-and-additions"]
)
@LAYOUTS
def test_vanilla_content_in_a_profile_does_not_block_the_removal(
    game: Game, database: dict[str, object], runtime: str
) -> None:
    """Every profile holds a stash; a mod that changes it can still be removed without force."""
    profile = game.build(database, runtime=runtime)
    before = profile.read_bytes()

    services.remove_mod(game.root, MOD)

    assert capture(game.root).mods == {MOD: ("1.0.0", "removed")}
    assert profile.read_bytes() == before


def test_the_blocked_removal_names_only_what_the_mod_added(game: Game) -> None:
    """Content the mod added still stands in the way, without any vanilla ID beside it."""
    game.build({**EVERY_OVERRIDE, **ADDITIONS}, modded=True)
    before = capture(game.root)

    with pytest.raises(ProfileResidueError) as refusal:
        services.remove_mod(game.root, MOD)

    assert {found for residue in refusal.value.residues for found in residue.ids} == MOD_IDS | {"gadget"}
    assert capture(game.root).differences(before) == []


def test_the_profile_check_does_not_report_vanilla_content(game: Game) -> None:
    """The check over all mods finds nothing in a profile with vanilla content only."""
    game.build(EVERY_OVERRIDE)

    assert not services.check_profiles(game.root).residues


# --- SPT's database cannot answer -----------------------------------------------------


def _remove_tree(folder: Path) -> None:
    """Delete ``folder`` with the files in it."""
    for path in sorted(folder.rglob("*"), reverse=True):
        if path.is_dir():
            path.rmdir()
        else:
            path.unlink()
    folder.rmdir()


def _without(*paths: str) -> Damage:
    """Return a damage that deletes files of the database."""

    def _damage(database: Path) -> None:
        for path in paths:
            (database / path).unlink()

    return _damage


def _holding(content: str, *paths: str) -> Damage:
    """Return a damage that replaces files of the database by ``content``."""

    def _damage(database: Path) -> None:
        for path in paths:
            (database / path).write_text(content, encoding="utf-8")

    return _damage


def _items_unreadable(database: Path) -> None:
    """Put a folder in the place of the file, so that reading it fails for every user."""
    items = database / "templates/items.json"
    items.unlink()
    write_files(items, {"note.txt": "not a file"})


def _traders_missing(database: Path) -> None:
    """Delete the folder of all traders."""
    _remove_tree(database / "traders")


# The files that have to name content, and with them the one that may be missing
# but has to be whole where it is there.
NAMING = ("templates/items.json", "templates/quests.json", "templates/achievements.json", "hideout/production.json")
WHOLE = (*NAMING, "globals.json")
TRADERS = tuple(f"traders/{trader}/base.json" for trader in (VANILLA_TRADER, FOLDER_ONLY_TRADER))
# Cut off in the middle, with an ID still readable in it.
CUT_OFF = f'{{"{VANILLA_ITEM}": {{"_id": "{VANILLA_ITEM}"'

DAMAGES = pytest.mark.parametrize(
    "damage",
    [
        pytest.param(_remove_tree, id="no-database"),
        pytest.param(_items_unreadable, id="unreadable-items"),
        pytest.param(_traders_missing, id="no-traders"),
        pytest.param(_without(*TRADERS), id="traders-without-base"),
        pytest.param(_holding(CUT_OFF, *TRADERS), id="cut-off-traders"),
        *(pytest.param(_without(path), id=f"no-{Path(path).stem}") for path in NAMING),
        *(pytest.param(_holding("", path), id=f"empty-{Path(path).stem}") for path in WHOLE),
        *(pytest.param(_holding(CUT_OFF, path), id=f"cut-off-{Path(path).stem}") for path in WHOLE),
        *(pytest.param(_holding("{}", path), id=f"{Path(path).stem}-without-ids") for path in NAMING),
    ],
)


def _plan(root: Path) -> None:
    """Ask what a cleanup would remove."""
    services.plan_profile_cleanup(root, MOD)


def _force_removal_and_clean(root: Path) -> None:
    """Remove the mod by force together with its profile content."""
    services.remove_mod(root, MOD, force=True, clean_profiles=True)


@pytest.mark.parametrize(
    "attempt",
    [_plan, _clean_by_service, _remove_and_clean_by_service, _force_removal_and_clean],
    ids=["plan", "clean", "remove", "forced-remove"],
)
@DAMAGES
def test_without_knowing_the_vanilla_content_no_profile_is_cleaned(
    game: Game, damage: Damage, attempt: Callable[[Path], None]
) -> None:
    """Cleanup refuses instead of guessing, and neither profile nor mod changes.

    The message is the only thing a player gets, so it speaks of neither git
    nor its vocabulary.
    """
    game.build({**EVERY_OVERRIDE, **ADDITIONS}, modded=True, damage=damage)
    before = capture(game.root)
    message = ""

    try:
        attempt(game.root)
    except SptmodError as error:
        assert not isinstance(error, (GitError, ProfileResidueError))
        message = str(error)

    assert capture(game.root).differences(before) == []
    assert game.backups() == []
    assert message
    assert not any(word in message.lower() for word in ("git", "commit", "repository", "traceback"))


@CLEANUPS
@LAYOUTS
def test_the_cleanup_needs_no_globals_file(game: Game, clean: Callable[[Path], None], runtime: str) -> None:
    """Without ``globals.json`` the mod's content goes and all of SPT's own stays.

    The file holds settings and presets, and no ID a cleanup takes out of a
    profile, so its absence is no reason to refuse. The mod here changes every
    kind of vanilla content, the presets of that file included.
    """
    profile = game.build(
        {**EVERY_OVERRIDE, **ADDITIONS}, runtime=runtime, modded=True, damage=_without("globals.json")
    )
    plan = services.plan_profile_cleanup(game.root, MOD)
    assert {found for removal in plan.removals for found in removal.ids} == MOD_IDS | {"gadget"}

    clean(game.root)

    assert json.loads(profile.read_bytes()) == _profile(modded=False)
    assert [backup.name for backup in game.backups()] == ["player.json"]


def test_one_damaged_trader_among_others_does_not_stop_the_cleanup(game: Game) -> None:
    """The folder name still identifies the trader, so his standing stays and the mod's goes.

    Guards against refusing every cleanup over one broken file.
    """
    damage = _holding(CUT_OFF, f"traders/{VANILLA_TRADER}/base.json")
    profile = game.build({**EVERY_OVERRIDE, **ADDITIONS}, modded=True, damage=damage)

    services.clean_profile(game.root, MOD)

    assert json.loads(profile.read_bytes()) == _profile(modded=False)


def test_a_mod_without_content_ids_needs_no_database(game: Game) -> None:
    """There is nothing to tell apart, so plan, cleanup and removal work as ever."""
    profile = game.build({"locales/en.json": {"greeting": "hello"}}, damage=_remove_tree)
    before = profile.read_bytes()

    assert not services.plan_profile_cleanup(game.root, MOD).removals
    assert services.clean_profile(game.root, MOD).profiles == []
    services.remove_mod(game.root, MOD, clean_profiles=True)

    assert capture(game.root).mods == {MOD: ("1.0.0", "removed")}
    assert profile.read_bytes() == before


def test_a_removal_without_cleanup_works_without_the_database(game: Game) -> None:
    """Content the profile does not hold blocks nothing, database or not."""
    profile = game.build({"items/added.json": {MOD_ITEM: {"_id": MOD_ITEM}}}, damage=_remove_tree)
    before = profile.read_bytes()

    services.remove_mod(game.root, MOD)

    assert capture(game.root).mods == {MOD: ("1.0.0", "removed")}
    assert profile.read_bytes() == before


# --- cleanup belongs to a removal that happens ------------------------------------------


def test_a_refused_removal_leaves_the_profiles_alone(game: Game) -> None:
    """When another mod now provides one of its files, the mod stays, and so does its content.

    Cleaning first takes the mod's items out of the profile although the mod
    is still installed and still adds them to the game.
    """
    game.build(ADDITIONS, modded=True, client_files={SHARED_DLL: "MZ from Overhaul"})
    game.install({**_mod_files("SPT", {}, name="Patch"), SHARED_DLL: "MZ from Patch"}, force=True)
    before = capture(game.root)

    with pytest.raises(ConflictError, match="Patch"):
        services.remove_mod(game.root, MOD, clean_profiles=True)

    assert capture(game.root).differences(before) == []
    assert game.backups() == []
