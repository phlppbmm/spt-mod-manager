"""Player profiles that use the content of mods in every place a profile has.

:func:`played_profile` builds the same profile with or without the content of
a mod, so the profile a cleanup has to leave behind is simply the one built
without it. Profiles are written the way the game writes them, without any
white space, which makes that comparison one of bytes.
"""

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from blackbox.archives import ModBuild, server_mod
from blackbox.game import (
    VANILLA_ACHIEVEMENT,
    VANILLA_QUEST,
    VANILLA_RECIPE,
    VANILLA_RIFLE,
    VANILLA_ROUBLES,
    VANILLA_STASH_TEMPLATE,
    VANILLA_TRADER,
)
from blackbox.operations import Operations, Outcome, Refusal, either

PROFILE_RESIDUE = Refusal(8, "PROFILE_RESIDUE")

STASH = "68a1f0c2d4e5b6a7c8d90001"
RIFLE = "68a1f0c2d4e5b6a7c8d90002"
MONEY = "68a1f0c2d4e5b6a7c8d90003"
_VANILLA_BUILD = {"Id": "v", "Name": "Vanilla", "Items": [{"_id": "v1", "_tpl": VANILLA_RIFLE}]}

type Entry = dict[str, object]


@dataclass(frozen=True)
class Content:
    """What one mod adds to the game, with IDs derived from ``number``.

    ``case`` is an item things can be stored in, ``scope`` one that goes on a
    weapon and ``unplaced`` one that a profile mentions only where nobody can
    tell what it means.
    """

    number: int

    def _id(self, kind: int) -> str:
        return f"68c0ffee{self.number:08x}{kind:08x}"

    @property
    def case(self) -> str:
        """The template of the storage case."""
        return self._id(1)

    @property
    def scope(self) -> str:
        """The template of the weapon scope."""
        return self._id(2)

    @property
    def unplaced(self) -> str:
        """The template of the item without a known place."""
        return self._id(3)

    @property
    def trader(self) -> str:
        """The trader."""
        return self._id(4)

    @property
    def quest(self) -> str:
        """The quest."""
        return self._id(5)

    @property
    def recipe(self) -> str:
        """The hideout recipe."""
        return self._id(6)

    @property
    def achievement(self) -> str:
        """The achievement."""
        return self._id(7)

    @property
    def owned_case(self) -> str:
        """The case in the stash of the player, not its template."""
        return self._id(0x11)

    @property
    def owned_scope(self) -> str:
        """The scope on the rifle of the player, not its template."""
        return self._id(0x12)

    @property
    def owned_money(self) -> str:
        """The roubles inside the case of the player."""
        return self._id(0x13)

    def database(self) -> dict[str, bytes]:
        """Return the ``db`` files a server mod adds this content with."""
        return {
            "db/items/items.json": _json({item: {"_id": item} for item in (self.case, self.scope, self.unplaced)}),
            f"db/traders/{self.trader}/base.json": _json({"_id": self.trader, "nickname": "Modder"}),
            "db/quests/quests.json": _json([{"_id": self.quest, "QuestName": "Modded"}]),
            "db/hideout/production.json": _json({"recipes": [{"_id": self.recipe, "endProduct": self.case}]}),
            "db/achievements/achievements.json": _json([{"id": self.achievement, "rarity": "Rare"}]),
        }

    def mod(self, name: str, version: str = "1.0.0") -> ModBuild:
        """Return a server mod adding this content."""
        return server_mod(name, version, files=self.database())

    def places(self) -> dict[tuple[str, str], set[str]]:
        """Return what :func:`played_profile` uses, as IDs per character and category.

        The character is empty for what both characters share.
        """
        return {
            ("pmc", "item"): {self.case, self.scope},
            ("pmc", "encyclopedia"): {self.case},
            ("pmc", "wishlist"): {self.scope},
            ("pmc", "trader"): {self.trader},
            ("pmc", "quest"): {self.quest},
            ("pmc", "repeatable-quest"): {self.trader},
            ("pmc", "task-counter"): {self.quest},
            ("pmc", "hideout-production"): {self.recipe},
            ("pmc", "hideout-area"): {self.case},
            ("pmc", "unlocked-recipe"): {self.recipe},
            ("pmc", "insured-item"): {self.owned_case},
            ("pmc", "achievement"): {self.achievement},
            ("scav", "item"): {self.case},
            ("", "trader-purchase"): {self.trader},
            ("", "insurance"): {self.trader, self.scope},
            ("", "dialogue"): {self.trader, self.quest},
            ("", "userbuild"): {self.scope},
        }


def played_profile(nickname: str, profile_id: str, *used: Content, mentions: Iterable[str] = ()) -> bytes:
    """Return a profile using vanilla content and, in every known place, that of ``used``.

    Args:
        nickname: The name of the character.
        profile_id: The ID of the profile, also its file name.
        used: The mods whose content the player uses, numbered 0 or 1.
        mentions: IDs standing where no rule says what they mean.
    """
    pmc: Entry = {
        "_id": profile_id,
        "Info": {"Nickname": nickname, "Side": "Usec", "Level": 17},
        "Inventory": _inventory(used),
        "Encyclopedia": {VANILLA_ROUBLES: True, VANILLA_RIFLE: True, **{mod.case: True for mod in used}},
        "WishList": {VANILLA_RIFLE: 1, **{mod.scope: 0 for mod in used}},
        "TradersInfo": {trader: {"standing": 0.35} for trader in [VANILLA_TRADER, *[mod.trader for mod in used]]},
        "Quests": [{"qid": quest, "status": 2} for quest in [VANILLA_QUEST, *[mod.quest for mod in used]]],
        "RepeatableQuests": [
            {
                "name": "Daily",
                "activeQuests": [
                    {"_id": f"daily-{trader}", "traderId": trader}
                    for trader in [VANILLA_TRADER, *[mod.trader for mod in used]]
                ],
                "inactiveQuests": [],
            }
        ],
        "TaskConditionCounters": {
            f"counter-{quest}": {"sourceId": quest, "value": 3}
            for quest in [VANILLA_QUEST, *[mod.quest for mod in used]]
        },
        "Hideout": _hideout(used),
        "UnlockedInfo": {"unlockedProductionRecipe": [VANILLA_RECIPE, *[mod.recipe for mod in used]]},
        "InsuredItems": [
            {"tid": VANILLA_TRADER, "itemId": item} for item in [RIFLE, *[mod.owned_case for mod in used]]
        ],
        "Achievements": {VANILLA_ACHIEVEMENT: 1750000000, **{mod.achievement: 1750000001 for mod in used}},
    }
    scav_items = [_item("scav", VANILLA_RIFLE), *[_item(f"scav-{mod.case}", mod.case) for mod in used]]
    scav: Entry = {"Inventory": {"items": scav_items}}
    return _json(
        {
            "info": {"id": profile_id, "username": nickname.lower(), "edition": "Standard"},
            "characters": {"pmc": pmc, "scav": scav},
            "traderPurchases": {trader: {"count": 1} for trader in [VANILLA_TRADER, *[mod.trader for mod in used]]},
            "insurance": [
                {
                    "traderId": VANILLA_TRADER,
                    "items": [
                        _item("lost", VANILLA_RIFLE),
                        *[_item(f"lost-{mod.scope}", mod.scope, "lost") for mod in used],
                    ],
                },
                *[{"traderId": mod.trader, "items": [_item("lost too", VANILLA_ROUBLES)]} for mod in used],
            ],
            "dialogues": _dialogues(used),
            "userbuilds": {
                "weaponBuilds": [
                    _VANILLA_BUILD,
                    *[{"Id": "m", "Name": "Modded", "Items": [_item("m1", mod.scope)]} for mod in used],
                ],
                "equipmentBuilds": [],
            },
            "spt": {"version": "4", "notes": list(mentions)},
        }
    )


def remove(operations: Operations, name: str, *, force: bool = False, clean_profiles: bool = False) -> Outcome:
    """Remove one mod, over profile residue or together with it when told so."""
    options = [*(["--force"] if force else []), *(["--clean-profiles"] if clean_profiles else [])]
    return either(
        operations,
        ["remove", name, "--yes", *options],
        "remove_mod",
        name=name,
        force=force,
        clean_profiles=clean_profiles,
    )


def _inventory(used: Sequence[Content]) -> Entry:
    """Return the stash: a case with money in it and a scope on the rifle per mod."""
    items = [
        _item(STASH, VANILLA_STASH_TEMPLATE),
        _item(RIFLE, VANILLA_RIFLE, STASH),
        _item(MONEY, VANILLA_ROUBLES, STASH),
    ]
    for mod in used:
        items += [
            _item(mod.owned_case, mod.case, STASH),
            _item(mod.owned_money, VANILLA_ROUBLES, mod.owned_case),
            _item(mod.owned_scope, mod.scope, RIFLE),
        ]
    return {
        "items": items,
        "stash": STASH,
        "fastPanel": {"Item4": RIFLE, **{f"Item{5 + mod.number}": mod.owned_case for mod in used}},
        "favoriteItems": [RIFLE, *[mod.owned_scope for mod in used]],
    }


def _hideout(used: Sequence[Content]) -> Entry:
    """Return a hideout with a vanilla slot and one for each mod, empty without it."""
    slots: list[Entry] = [{"locationIndex": 0, "item": [_item("fuel", VANILLA_ROUBLES)]}]
    for number in range(2):
        filled = [{"item": [_item("part", mod.case)]} for mod in used if mod.number == number]
        slots.append({"locationIndex": number + 1, **(filled[0] if filled else {})})
    recipes = [VANILLA_RECIPE, *[mod.recipe for mod in used]]
    return {
        "Production": {recipe: {"Progress": 12.5, "RecipeId": recipe} for recipe in recipes},
        "Areas": [{"type": 4, "level": 2, "slots": slots}],
    }


def _dialogues(used: Sequence[Content]) -> Entry:
    """Return the mail: one from a vanilla trader about every quest, one from each modded trader."""
    quests = [VANILLA_QUEST, *[mod.quest for mod in used]]
    return {
        VANILLA_TRADER: {"_id": VANILLA_TRADER, "messages": [{"_id": q, "templateId": f"{q} 0"} for q in quests]},
        **{mod.trader: {"_id": mod.trader, "messages": []} for mod in used},
    }


def _item(item_id: str, template: str, parent: str | None = None) -> Entry:
    place: Entry = {} if parent is None else {"parentId": parent, "slotId": "main"}
    return {"_id": item_id, "_tpl": template, **place}


def _json(document: object) -> bytes:
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode()
