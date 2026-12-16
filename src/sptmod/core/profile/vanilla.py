"""The content IDs SPT itself ships, which no profile cleanup may touch."""

import json
import re
from pathlib import Path
from typing import Final

from sptmod.core.game_dir import GameLayout
from sptmod.core.profile.ids import ModIds

DATABASE_DIR_NAME: Final = "database"
_TRADERS_DIR_NAME: Final = "traders"
_ID_DIR_NAMES: Final = ("templates", _TRADERS_DIR_NAME, "hideout")
_ID_FILE_NAMES: Final = (
    "templates/items.json",
    "templates/quests.json",
    "templates/achievements.json",
    "hideout/production.json",
)

_ID_TOKEN: Final = re.compile(rb"(?<![0-9a-fA-F])[0-9a-fA-F]{24}(?![0-9a-fA-F])")


def read_vanilla_ids(layout: GameLayout) -> set[str] | None:
    """Return the IDs in SPT's own database, or ``None`` when it is not whole.

    An ID that is missing here would be taken for one of the mod, so the files
    that name SPT's items, quests, achievements and recipes have to be there and
    intact, and at least one trader. ``globals.json`` names none of those, so it
    may be missing, but not damaged. The files hold tens of megabytes, so
    callers read them once, and only for a mod that has any content ID.
    """
    database = layout.root / layout.spt_data_dir / DATABASE_DIR_NAME
    traders = database / _TRADERS_DIR_NAME
    settings = database / "globals.json"
    ids: set[str] = set()
    try:
        if settings.exists():
            _ensure_json(settings)
            ids |= _ids_in(settings)
        for name in _ID_FILE_NAMES:
            _ensure_json(database / name)
            found = _ids_in(database / name)
            if not found:
                return None
            ids |= found
        folders = [entry for entry in traders.iterdir() if entry.is_dir()]
        if not any(_is_json(folder / "base.json") for folder in folders):
            return None
        ids.update(folder.name for folder in folders)
        for name in _ID_DIR_NAMES:
            for parent, _, files in (database / name).walk(on_error=_stop):
                for file in files:
                    ids |= _ids_in(parent / file)
    except (OSError, ValueError):
        return None
    return ids


def without_vanilla(ids: ModIds, vanilla: set[str]) -> ModIds:
    """Return ``ids`` without the ones SPT ships, which the mod only overrides."""
    return ModIds(
        items=ids.items - vanilla,
        traders=ids.traders - vanilla,
        quests=ids.quests - vanilla,
        recipes=ids.recipes - vanilla,
        achievements=ids.achievements - vanilla,
        warnings=ids.warnings,
    )


def _ensure_json(file: Path) -> None:
    """Raise ``ValueError`` or ``OSError`` unless ``file`` holds intact JSON."""
    json.loads(file.read_bytes())


def _is_json(file: Path) -> bool:
    try:
        _ensure_json(file)
    except (OSError, ValueError):
        return False
    return True


def _stop(error: OSError) -> None:
    raise error


def _ids_in(file: Path) -> set[str]:
    return {token.decode("ascii") for token in _ID_TOKEN.findall(file.read_bytes())}
