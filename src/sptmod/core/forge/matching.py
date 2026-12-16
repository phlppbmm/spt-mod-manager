"""Which mods of the Forge the mods of an installation could be.

Nothing here decides anything: the result is what a player is asked about.
"""

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from sptmod.core.forge.catalog import CatalogMod
from sptmod.core.models import ACTIVE_STATES, ModInfo, ModType

type MatchReason = Literal["identifier", "name"]

# What adopting a mod appends to a name that is taken already.
_NAME_ADDITION: Final = re.compile(r" \((?:client|server)\)(?: \d+)?$")


@dataclass(frozen=True)
class Match:
    """The mods of the Forge ``mod`` could be.

    ``clear`` is set when there is one only and nothing speaks against it.
    """

    mod: ModInfo
    candidates: list[CatalogMod]
    reason: MatchReason
    clear: bool


def are_halves(one: ModInfo, other: ModInfo) -> bool:
    """Return whether the two can be the server and the client half of one mod."""
    return {one.mod_type, other.mod_type} == {ModType.SERVER, ModType.CLIENT}


def find_matches(
    wanted: Sequence[ModInfo],
    identifiers: Mapping[str, Collection[str]],
    present: Sequence[ModInfo],
    cached: Sequence[CatalogMod],
) -> list[Match]:
    """Return a match for every mod of ``wanted`` there are candidates for.

    Args:
        wanted: The mods to find on the Forge.
        identifiers: The identifiers found in the files of a mod, by its name.
        present: Every active and disabled mod.
        cached: The mods of the Forge.
    """
    found: list[tuple[ModInfo, list[CatalogMod], MatchReason, set[str]]] = []
    for mod in wanted:
        own = {text.casefold() for text in (mod.guid, *identifiers.get(mod.name, ())) if text}
        candidates = [row for row in cached if row.guid and row.guid.casefold() in own]
        reason: MatchReason = "identifier" if candidates else "name"
        candidates = candidates or [row for row in cached if _is_named_like(mod, row)]
        free = [row for row in candidates if not _is_taken(mod, row, present)]
        if free:
            found.append((mod, free, reason, own))
    return [
        Match(
            mod=mod,
            candidates=candidates,
            reason=reason,
            clear=len(candidates) == 1
            and _is_sure(mod, candidates[0], reason, own)
            and not _is_by_another(mod, candidates[0])
            and _is_undisputed(mod, [other for other, rows, *_ in found if other != mod and candidates[0] in rows]),
        )
        for mod, candidates, reason, own in found
    ]


def _is_taken(mod: ModInfo, row: CatalogMod, present: Sequence[ModInfo]) -> bool:
    return any(other.forge_id == str(row.id) and not are_halves(mod, other) for other in present)


def _is_sure(mod: ModInfo, row: CatalogMod, reason: MatchReason, own: Collection[str]) -> bool:
    """Return whether what led from ``mod`` to ``row`` leaves no doubt.

    Several identifiers mean that the mod brings another one along. Two that are
    only called the same although both have an identifier are different mods. The
    files of a disabled mod were not looked into, so only a recorded identifier counts.
    """
    if reason == "identifier":
        return len(own) == 1
    return _plain_name(mod) == row.name and not (own and row.guid) and mod.state in ACTIVE_STATES


def _is_undisputed(mod: ModInfo, rivals: Sequence[ModInfo]) -> bool:
    return not rivals or (len(rivals) == 1 and are_halves(mod, rivals[0]))


def _is_named_like(mod: ModInfo, row: CatalogMod) -> bool:
    name = _folded(_plain_name(mod))
    return bool(name) and name in (_folded(row.name), _folded(row.slug), _folded(row.author + row.name))


def _is_by_another(mod: ModInfo, row: CatalogMod) -> bool:
    """Return whether both authors are known and have nothing in common."""
    here, there = _folded(mod.author), _folded(row.author)
    return here not in there and there not in here


def _plain_name(mod: ModInfo) -> str:
    return _NAME_ADDITION.sub("", mod.name)


def _folded(text: str) -> str:
    return "".join(character for character in text.casefold() if character.isalnum())
