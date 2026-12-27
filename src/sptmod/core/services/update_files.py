"""What an update does with every file of a mod, and what becomes of its settings."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from sptmod.core.game_dir import BEPINEX_CONFIG_DIR, GameLayout
from sptmod.core.models import Conflict
from sptmod.core.modmeta import PACKAGE_JSON_NAME
from sptmod.core.ownership import Layer, Ledger
from sptmod.core.records import Tree, TreeEntry, folded
from sptmod.core.services.common import owning_mod_dir

# Files that hold nothing but settings.
_PLAIN_SETTINGS_SUFFIXES: Final[frozenset[str]] = frozenset({".cfg", ".conf", ".ini", ".toml"})
# The files players and mods keep settings in.
_SETTINGS_SUFFIXES: Final[frozenset[str]] = _PLAIN_SETTINGS_SUFFIXES | {
    ".json",
    ".json5",
    ".jsonc",
    ".txt",
    ".xml",
    ".yaml",
    ".yml",
}
_SETTINGS_WORDS: Final[tuple[str, ...]] = ("config", "cfg", "setting")
_DATABASE_DIR_NAME: Final = "db"


@dataclass(frozen=True)
class FileUpdate:
    """What an update changes.

    Attributes:
        changes: The files to write and, mapped to ``None``, to delete.
        dropped: Files the new version does not ship that stay in place,
            because they belong to somebody else from now on.
        carried: Edited settings that replace the default of the new version,
            at their new place or under a mod that ships the same default.
        warnings: What the player should know about their settings.
    """

    changes: dict[Path, TreeEntry | None]
    dropped: list[Path]
    carried: dict[Path, TreeEntry]
    warnings: list[Conflict]


def plan_file_update(
    ledger: Ledger, layout: GameLayout, mod: str, shipped: Tree, others: Collection[str]
) -> FileUpdate:
    """Work out how the files of ``mod`` turn into ``shipped``.

    ``others`` are the other active mods; a file of theirs ``mod`` was written
    over comes back when the new version does not ship it. Files below
    ``BepInEx/config`` the new version does not ship stay as they are.
    """
    owned = ledger.owned(mod)
    edited = [file for file, layer in owned.items() if is_edited(file, layer, layout)]
    kept = [file for file in edited if file in shipped]
    gone = [file for file in owned if file not in shipped and not file.is_relative_to(BEPINEX_CONFIG_DIR)]
    beneath = {file: ledger.beneath(file, others) for file in gone}
    # Edited settings the other mod came with just the same are as good for that one.
    passed_on = [
        file for file in edited if (layer := beneath.get(file)) is not None and layer.is_same_file(owned[file])
    ]
    lost = [file for file in edited if file in gone and file not in passed_on]
    places = _new_places(lost, [file for file in shipped if file not in owned], layout)
    # Settings edited for a mod on top that came with the same default.
    joined = [file for file in agreed_files(ledger, mod, shipped) if shipped[file].blob != ledger.tree[file].blob]

    changes: dict[Path, TreeEntry | None] = {
        file: layer.entry if (layer := beneath[file]) else None for file in gone
    }
    changes.update({file: owned[file].entry for file in passed_on})
    changes.update({file: entry for file, entry in shipped.items() if file not in kept})
    return FileUpdate(
        changes=changes,
        dropped=[
            *(file for file in gone if changes[file] is not None),
            *(file for file in ledger.covered(mod) if file not in shipped),
        ],
        carried={
            new: TreeEntry(shipped[new].mode, owned[old].entry.blob)
            for old, new in places.items()
            if shipped[new].blob != owned[old].entry.blob
        }
        | {file: ledger.tree[file] for file in joined},
        warnings=[
            *(
                _warning(mod, file, "keeps your settings, the new version ships other defaults for it")
                for file in kept
                if shipped[file].blob not in (owned[file].shipped, owned[file].entry.blob)
            ),
            *(
                _warning(
                    mod,
                    file,
                    f"is at {places[file].as_posix()} in the new version, your settings were moved there"
                    if file in places
                    else "held your settings and is not part of the new version any more",
                )
                for file in lost
            ),
        ],
    )


def agreed_files(ledger: Ledger, mod: str, shipped: Tree) -> set[Path]:
    """Return the files of ``shipped`` a mod on top of ``mod`` has just the same."""
    return {
        file
        for file in ledger.covered(mod)
        if file in shipped and shipped[file].blob in (ledger.tree[file].blob, ledger.layers[file][-1].shipped)
    }


def may_hold_settings(file: Path) -> bool:
    """Return whether ``file`` is of a kind settings are kept in."""
    return file.suffix.lower() in _SETTINGS_SUFFIXES and file.name != PACKAGE_JSON_NAME


def is_edited(file: Path, layer: Layer, layout: GameLayout) -> bool:
    """Return whether ``file`` holds settings somebody changed.

    What an adopted mod came with is unknown, so every file of it that is a
    setting by its name or place counts as changed.
    """
    if not may_hold_settings(file):
        return False
    if layer.shipped:
        return layer.entry.blob != layer.shipped
    return _is_named_as_settings(file, layout)


def _is_named_as_settings(file: Path, layout: GameLayout) -> bool:
    """Return whether the name or the place of ``file`` says that it holds settings."""
    parts = [part.casefold() for part in file.relative_to(owning_mod_dir(file, layout) or Path()).parts]
    if _DATABASE_DIR_NAME in parts[:-1]:
        return False
    return file.suffix.lower() in _PLAIN_SETTINGS_SUFFIXES or (
        file.suffix.lower() in _SETTINGS_SUFFIXES and any(word in part for part in parts for word in _SETTINGS_WORDS)
    )


def _new_places(lost: Sequence[Path], added: Sequence[Path], layout: GameLayout) -> dict[Path, Path]:
    """Return where the new version keeps the settings files ``lost``.

    That is the same path spelled differently, or the only added file of that
    name when only one lost file has it. A place that is none for settings is
    left to the new version.
    """
    places: dict[Path, Path] = {}
    for old in lost:
        respelled = [new for new in added if folded(new) == folded(old)]
        namesakes = [new for new in added if new.name == old.name]
        if respelled:
            places[old] = respelled[0]
        elif len(namesakes) == 1 and [file.name for file in lost].count(old.name) == 1:
            places[old] = namesakes[0]
    return {old: new for old, new in places.items() if _is_named_as_settings(new, layout)}


def _warning(mod: str, file: Path, detail: str) -> Conflict:
    return Conflict(
        kind="tracked-file",
        severity="warning",
        message=f"{file.as_posix()} {detail}",
        path=file,
        mod=mod,
    )
