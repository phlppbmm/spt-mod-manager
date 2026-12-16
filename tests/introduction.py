"""The one place that knows how setup and the return to it are called and answered.

A plain import module, not a pytest plugin. Everything goes through
``sptmod rpc``, the way the desktop app does it. The design fixes the function
names and what they report, not the names of the result fields; those are
assumed here and nowhere else, so aligning them is a change of this file only.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from conftest import invoke_rpc
from fixture_types import JsonDict
from sptmod.core import services
from sptmod.core.errors import SptmodError

# Assumed names of the fields the design describes in words.
_NOT_ADOPTED = "not_adopted"
_REASON = "reason"
_MODS_THAT_GO = "mods_removed"
_MODS_THAT_COME_BACK = "mods_restored"
_PROFILES = "profiles"
_PROFILES_THAT_GO = "profiles_removed"
_NOTICE = "notice"

ALREADY_SET_UP = "ALREADY_INITIALIZED"

_VERSION_CONTROL_WORDS = re.compile(r"\b(git|commit\w*|repositor\w+|branch\w*|untracked|revert\w*)\b", re.IGNORECASE)


class RefusedError(SptmodError):
    """sptmod answered with an error; ``code`` is its machine-readable kind."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Introduction:
    """What setting up a folder reported.

    ``found`` are the mods that were there, ``refused`` maps the path of every
    mod that could not be adopted to the reason.
    """

    found: list[str]
    refused: dict[str, str]


@dataclass(frozen=True)
class ReturnPlan:
    """What going back to the state at setup would change."""

    available: bool
    reason: str
    date: str
    going: list[str]
    coming_back: list[str]
    profiles: list[str]
    profiles_going: list[str]


def call(name: str, request: JsonDict) -> JsonDict:
    """Call ``sptmod rpc <name>`` and return its result.

    Raises:
        RefusedError: sptmod answered with an error, or not at all.
    """
    exit_code, lines = invoke_rpc(name, request)
    if not lines:
        raise RefusedError(f"{name} ended with {exit_code} and no answer", "NO_ANSWER")
    data: JsonDict = lines[-1]["data"]
    if exit_code != 0:
        raise RefusedError(str(data["error"]), str(data["code"]))
    return data


def set_up(root: Path, adopt: Sequence[str] | bool) -> Introduction:
    """Set up the folder at ``root``, adopting no, all or the named mods."""
    data = call("init_game_dir", {"path": str(root), "adopt": adopt if isinstance(adopt, bool) else list(adopt)})
    return Introduction(
        found=list(data["pre_existing_mods"]),
        refused={str(entry["path"]): str(entry[_REASON]) for entry in data.get(_NOT_ADOPTED, [])},
    )


def adopt_one(root: Path, path: str) -> None:
    """Adopt the mod at ``path`` the way the app does, without answering any question."""
    call("adopt_mod", {"path": str(root), "target": path})


def plan_return(root: Path) -> ReturnPlan:
    """Ask what going back to the state at setup would change."""
    data = call("plan_restore_setup", {"path": str(root)})
    return ReturnPlan(
        available=bool(data["available"]),
        reason=str(data[_REASON]),
        date=str(data["date"] or ""),
        going=sorted(data[_MODS_THAT_GO]),
        coming_back=sorted(data[_MODS_THAT_COME_BACK]),
        profiles=sorted(Path(profile).name for profile in data[_PROFILES]),
        profiles_going=sorted(Path(profile).name for profile in data.get(_PROFILES_THAT_GO, [])),
    )


def return_to_setup(root: Path) -> str:
    """Go back to the state at setup and return the notice of the result."""
    return str(call("restore_setup", {"path": str(root)})[_NOTICE])


def active_mods(root: Path) -> dict[str, tuple[str, str]]:
    """Return name and version of every active mod by the path it was adopted from.

    A mod that was not adopted is listed by what it was installed from.
    """
    return {mod.source: (mod.name, mod.version) for mod in services.list_mods(root)}


def is_plain(message: str) -> bool:
    """Return whether ``message`` says something, and nothing about version control."""
    return bool(message.strip()) and _VERSION_CONTROL_WORDS.search(message) is None
