"""What was moved into a game directory from an older one, in the user's config directory.

For every game directory a player moved to, the store remembers the installation
the move came from and the mods that were active there. So sptmod can still say
which of them are missing when the old folder is long gone. The document lies
beside the mod sets and is kept the same way: one that cannot be read is
reported instead of being taken for an empty one.
"""

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import platformdirs

from sptmod.core.models import Json
from sptmod.core.modmeta import InvalidMetadataError

MOVES_FILE_NAME: Final = "moves.json"

STORE_VERSION: Final = 1

_APP_NAME: Final = "sptmod"
_TEMP_PREFIX: Final = ".moves-"
_VERSION_KEY: Final = "version"
_GAMES_KEY: Final = "games"


@dataclass(frozen=True)
class RecordedMod:
    """A mod that was active in the old installation.

    ``names`` holds several names for the parts of one mod. ``forge_id`` is
    ``None`` while nobody said which mod of the Forge it is.
    """

    names: list[str]
    forge_id: int | None
    version: str


@dataclass(frozen=True)
class RecordedMove:
    """The installation a player moved from, as it was at the last move.

    ``profiles`` holds, for each profile that was moved, the SHA-256 of what
    the new installation had in its place right before, empty for nothing.
    """

    source: Path
    source_version: str
    mods: list[RecordedMod] = field(default_factory=list[RecordedMod])
    profiles: dict[str, str] = field(default_factory=dict[str, str])


def default_moves_path() -> Path:
    """Return the path of the store in the user's config directory."""
    return platformdirs.user_config_path(_APP_NAME, appauthor=False) / MOVES_FILE_NAME


def load_move(store: Path, game_dir: Path) -> RecordedMove | None:
    """Return what ``store`` knows about the move into ``game_dir``, ``None`` without one.

    Raises:
        InvalidMetadataError: the store cannot be read or holds something else.
    """
    raw = _read_store(store).get(_key(game_dir))
    if raw is None:
        return None
    if isinstance(raw, dict):
        source, version, mods = raw.get("source"), raw.get("source_version"), raw.get("mods")
        profiles = raw.get("profiles", {})
        if (
            isinstance(source, str)
            and isinstance(version, str)
            and isinstance(mods, list)
            and isinstance(profiles, dict)
        ):
            return RecordedMove(
                Path(source),
                version,
                [_read_mod(store, mod) for mod in mods],
                {name: str(content) for name, content in profiles.items()},
            )
    raise _damaged(store)


def save_move(store: Path, game_dir: Path, move: RecordedMove) -> None:
    """Remember ``move`` as the last one into ``game_dir``; the other entries stay.

    The file is written next to its target and moved into place, so a crash
    leaves the previous document intact.

    Raises:
        InvalidMetadataError: the store exists and cannot be read.
        OSError: the directory or the file cannot be written.
    """
    mods: list[Json] = [
        {"names": list[Json](mod.names), "forge_id": mod.forge_id, "version": mod.version} for mod in move.mods
    ]
    games = {
        **_read_store(store),
        _key(game_dir): {
            "source": str(move.source),
            "source_version": move.source_version,
            "mods": mods,
            "profiles": dict[str, Json](move.profiles),
        },
    }
    store.parent.mkdir(parents=True, exist_ok=True)
    descriptor, draft = tempfile.mkstemp(dir=store.parent, prefix=_TEMP_PREFIX)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump({_VERSION_KEY: STORE_VERSION, _GAMES_KEY: games}, handle, indent=2)
    os.replace(draft, store)


def _key(game_dir: Path) -> str:
    return str(game_dir.resolve())


def _damaged(store: Path) -> InvalidMetadataError:
    return InvalidMetadataError(
        f"{store} cannot be read. sptmod keeps there what was moved to a new installation. "
        f"Repair the file or move it away."
    )


def _read_store(store: Path) -> dict[str, Json]:
    """Return the entries of ``store`` by game directory, none when there is no store.

    Raises:
        InvalidMetadataError: the store cannot be read or holds something else.
    """
    try:
        document: Json = json.loads(store.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise _damaged(store) from error
    games = document.get(_GAMES_KEY) if isinstance(document, dict) else None
    if not isinstance(games, dict):
        raise _damaged(store)
    return games


def _read_mod(store: Path, raw: Json) -> RecordedMod:
    if isinstance(raw, dict):
        listed, forge_id, version = raw.get("names"), raw.get("forge_id"), raw.get("version")
        names = [name for name in listed if isinstance(name, str)] if isinstance(listed, list) else []
        if names and (forge_id is None or isinstance(forge_id, int)) and isinstance(version, str):
            return RecordedMod(names=names, forge_id=forge_id, version=version)
    raise _damaged(store)
