"""SPT's own database, as small as the cleanup of player profiles needs it.

A plain import module, not a pytest plugin. ``write_vanilla_database`` puts the
files naming SPT's own content into a synthetic game folder. Call it before the
folder is recorded, or the files count as a pending SPT update.
"""

import json
from pathlib import Path

STASH_TEMPLATE = "566abbc34bdc2d92178b4576"
VANILLA_ITEM = "5449016a4bdc2d6f028b456f"
VANILLA_TRADER = "54cb50c76803fa8b248b4571"
# A trader only the name of its folder identifies.
FOLDER_ONLY_TRADER = "54cb57776803fa99248b456e"
VANILLA_QUEST = "5936d90786f7742b1420ba5b"
VANILLA_RECIPE = "5d5589c1f934db045e6c5492"
VANILLA_ACHIEVEMENT = "6512eaa7f7c8b6e6fe0b9c0a"
# An ID only ``globals.json`` knows.
VANILLA_PRESET = "584147732459775a2b6d9f12"


def database_files(runtime: str = "SPT") -> dict[str, str]:
    """Return the database files of the runtime folder ``runtime``, by path."""
    documents: dict[str, object] = {
        "templates/items.json": {
            template: {"_id": template, "_name": name}
            for template, name in ((STASH_TEMPLATE, "stash"), (VANILLA_ITEM, "roubles"))
        },
        "templates/quests.json": {VANILLA_QUEST: {"_id": VANILLA_QUEST}},
        "templates/achievements.json": [{"id": VANILLA_ACHIEVEMENT}],
        "hideout/production.json": {"recipes": [{"_id": VANILLA_RECIPE}]},
        f"traders/{VANILLA_TRADER}/base.json": {"_id": VANILLA_TRADER, "nickname": "Prapor"},
        f"traders/{FOLDER_ONLY_TRADER}/base.json": {"nickname": "Therapist"},
        "globals.json": {"ItemPresets": {VANILLA_PRESET: {"_id": VANILLA_PRESET}}},
    }
    return {
        f"{runtime}/SPT_Data/database/{path}": json.dumps(document, indent=2) for path, document in documents.items()
    }


def write_vanilla_database(root: Path, runtime: str = "SPT") -> None:
    """Write SPT's own database into the game folder at ``root``."""
    for relative, content in database_files(runtime).items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
