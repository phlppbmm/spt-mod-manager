"""Linking mods to the Forge mod they are, so they get updates.

A mod that was adopted from an installation or installed from a file says
nowhere which mod of the Forge it is. What it looks like is only suggested; the
player confirms a link or declines it, and either answer is recorded without
touching a file.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Final

from sptmod.core.assembly import read_assembly
from sptmod.core.change import Step, store_steps
from sptmod.core.errors import CatalogUnavailableError, ConflictError, ModNotFoundError
from sptmod.core.forge.catalog import Catalog, CatalogMod, NoCompatibleVersionError
from sptmod.core.forge.matching import Match, MatchReason, are_halves, find_matches
from sptmod.core.game_dir import GameLayout, detect_layout, resolve_spt_version
from sptmod.core.models import (
    ACTIVE_STATES,
    LINK_CONFIRMED,
    LINK_DECLINED,
    TRAILER_MOD,
    TRAILER_MOD_LINK,
    CommitInfo,
    ModInfo,
    ModState,
)
from sptmod.core.modmeta import DLL_SUFFIX, build_trailers, version_key
from sptmod.core.ownership import present_ledger
from sptmod.core.repo import Repo
from sptmod.core.services.common import mods_in, open_catalog, resolve_present_mod
from sptmod.core.services.state import read_history
from sptmod.core.workspace import game_lock

NO_MOD_LIST: Final = (
    "Some of your mods are not linked to the Forge. Suggestions for them need the mod catalog of "
    "the Forge. Connect to the internet and sync the catalog."
)


@dataclass(frozen=True)
class LinkCandidate:
    """A mod of the Forge an installed mod could be.

    ``latest_version`` is the highest one for the SPT version of the game
    folder, without one the highest of all, and empty when none is known.
    ``reason`` says whether the mod's own identifier or its name led here.
    """

    mod_id: int
    name: str
    author: str
    latest_version: str
    detail_url: str
    reason: MatchReason


@dataclass(frozen=True)
class LinkSuggestion:
    """An installed mod without a link and what it could be on the Forge.

    ``clear`` is set when there is one candidate and nothing speaks against it.
    """

    name: str
    author: str
    installed_version: str
    source: str
    candidates: list[LinkCandidate]
    clear: bool


@dataclass(frozen=True)
class LinkSuggestions:
    """Outcome of :func:`suggest_links`.

    ``notice`` says why there cannot be any suggestions, empty when there can.
    """

    suggestions: list[LinkSuggestion] = field(default_factory=list[LinkSuggestion])
    notice: str = ""


@dataclass(frozen=True)
class ModLink:
    """The player's word that the mod ``name`` is the Forge mod ``mod_id``."""

    name: str
    mod_id: int


def suggest_links(path: Path, *, db_path: Path | None = None) -> LinkSuggestions:
    """Return what the mods of ``path`` without a link could be on the Forge.

    Looks at active and disabled mods, except the ones the player declined to
    link and the ones built in a folder of their own. Reads the cached mod list
    and the DLLs of the mods; nothing is asked online and nothing is changed.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory.
        GitError: git failed.
    """
    layout = detect_layout(path)
    repo = Repo(path)
    commits = read_history(repo)
    present = _present(commits)
    declined = _declined(commits)
    wanted = [
        mod
        for mod in present
        if not mod.forge_id and mod.name not in declined and not Path(mod.source).is_absolute()
    ]
    if not wanted:
        return LinkSuggestions()
    try:
        with open_catalog(db_path) as catalog:
            cached = catalog.search("")
            if not cached:
                return LinkSuggestions(notice=NO_MOD_LIST)
            matches = find_matches(wanted, _identifiers(repo, layout, commits, wanted), present, cached)
            spt_version = resolve_spt_version(layout, repo)
            suggestions = [_suggestion(catalog, match, spt_version) for match in matches]
    except CatalogUnavailableError:
        return LinkSuggestions(notice=NO_MOD_LIST)
    return LinkSuggestions(suggestions=sorted(suggestions, key=lambda item: (item.name.casefold(), item.name)))


def link_mods(path: Path, links: Sequence[ModLink], *, db_path: Path | None = None) -> list[ModInfo]:
    """Record which Forge mods the mods ``links`` names are, all of them or none.

    No file changes, so this also works while files of the game folder wait to
    be recorded. A mod that has the link already stays as it is, and one linked
    to another Forge mod is linked anew. Returns the mods as they are then.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory.
        ModNotFoundError: no active or disabled mod has one of the names.
        AmbiguousModError: several mods match a name.
        NoCompatibleVersionError: the cached mod list does not have a Forge mod.
        CatalogUnavailableError: the cached mod list cannot be opened.
        ConflictError: two mods would be the same Forge mod without being its
            server and its client half.
        OperationInProgressError: another operation holds the game directory.
        GitError: git failed.
    """
    detect_layout(path)
    repo = Repo(path)
    with open_catalog(db_path) as catalog, game_lock(path, "linking mods to the Forge"):
        commits = read_history(repo)
        present = {mod.name: mod for mod in _present(commits)}
        rows: dict[str, CatalogMod] = {}
        for link in links:
            row = catalog.get_mod(link.mod_id)
            if row is None:
                raise NoCompatibleVersionError(
                    f"The Forge mod {link.mod_id} is not in the mod catalog. Sync the catalog and try again."
                )
            rows[_resolve(commits, link.name).name] = row
        changed = {
            name: replace(
                present[name], forge_id=str(row.id), forge_version_id=_version_id(catalog, row, present[name].version)
            )
            for name, row in rows.items()
            if present[name].forge_id != str(row.id)
        }
        present.update(changed)
        _refuse_shared_links(changed, present)
        _record(
            repo,
            commits,
            [
                _answer(mod, f"mod: {mod.name} linked to {rows[name].name} on the Forge", LINK_CONFIRMED)
                for name, mod in changed.items()
            ],
        )
    return [present[name] for name in rows]


def unlink_mod(path: Path, name: str) -> ModInfo:
    """Take the link of the mod ``name`` away, or decline to link it.

    The mod gets no updates and no suggestions from then on; it can still be
    linked with :func:`link_mods`. No file changes. Returns the mod as it is
    then.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory.
        ModNotFoundError: no active or disabled mod has that name.
        AmbiguousModError: several mods match ``name``.
        OperationInProgressError: another operation holds the game directory.
        GitError: git failed.
    """
    detect_layout(path)
    repo = Repo(path)
    with game_lock(path, f"unlinking {name}"):
        commits = read_history(repo)
        mod = _resolve(commits, name)
        if mod.forge_id or mod.name not in _declined(commits):
            mod = replace(mod, forge_id="", forge_version_id="")
            _record(repo, commits, [_answer(mod, f"mod: {mod.name} not linked to the Forge", LINK_DECLINED)])
    return mod


def _present(commits: Sequence[CommitInfo]) -> list[ModInfo]:
    return [mod for mod in mods_in(commits) if mod.state != ModState.REMOVED]


def _resolve(commits: Sequence[CommitInfo], name: str) -> ModInfo:
    """Return the active or disabled mod named ``name``.

    Raises:
        ModNotFoundError: there is none, or it was removed.
        AmbiguousModError: several mods match ``name``.
    """
    mod = resolve_present_mod(mods_in(commits), name)
    if mod.state == ModState.REMOVED:
        raise ModNotFoundError(f"{mod.name} was removed, so it cannot be linked")
    return mod


def _declined(commits: Sequence[CommitInfo]) -> set[str]:
    """Return the names whose last answer was not to link the mod."""
    answers: dict[str, str] = {}
    for commit in commits:
        if TRAILER_MOD_LINK in commit.trailers:
            answers.setdefault(commit.trailers[TRAILER_MOD], commit.trailers[TRAILER_MOD_LINK])
    return {name for name, answer in answers.items() if answer == LINK_DECLINED}


def _identifiers(
    repo: Repo, layout: GameLayout, commits: Sequence[CommitInfo], mods: Sequence[ModInfo]
) -> dict[str, set[str]]:
    """Return the identifiers the DLLs of the active ones of ``mods`` declare.

    What a DLL merely holds as a literal counts only for a mod without a plugin.
    """
    ledger = present_ledger(repo, layout, commits)
    found: dict[str, set[str]] = {}
    for mod in mods:
        if mod.state not in ACTIVE_STATES:
            continue
        dlls = [
            read_assembly(repo.path / file) for file in ledger.owned(mod.name) if file.suffix.lower() == DLL_SUFFIX
        ]
        plugins = {plugin.guid for dll in dlls for plugin in dll.plugins}
        found[mod.name] = plugins or {text for dll in dlls for text in dll.literals}
    return found


def _suggestion(catalog: Catalog, match: Match, spt_version: str | None) -> LinkSuggestion:
    return LinkSuggestion(
        name=match.mod.name,
        author=match.mod.author,
        installed_version=match.mod.version,
        source=match.mod.source,
        candidates=[
            LinkCandidate(
                mod_id=row.id,
                name=row.name,
                author=row.author,
                latest_version=_latest_version(catalog, row, spt_version),
                detail_url=row.detail_url,
                reason=match.reason,
            )
            for row in match.candidates
        ],
        clear=match.clear,
    )


def _latest_version(catalog: Catalog, row: CatalogMod, spt_version: str | None) -> str:
    for wanted in (spt_version, None):
        try:
            return catalog.resolve_version(row.id, spt_version=wanted).version
        except NoCompatibleVersionError:
            continue
    return ""


def _version_id(catalog: Catalog, row: CatalogMod, version: str) -> str:
    """Return the Forge ID of exactly the version ``version``, empty when it is not known."""
    key = version_key(version)
    return next(
        (
            str(known.id)
            for known in catalog.get_versions(row.id)
            if known.version == version or (key is not None and version_key(known.version) == key)
        ),
        "",
    )


def _refuse_shared_links(changed: Mapping[str, ModInfo], present: Mapping[str, ModInfo]) -> None:
    """Refuse a link another mod of ``present`` has, unless the two are halves of one mod.

    Raises:
        ConflictError: there is such a mod; the message names it.
    """
    for mod in changed.values():
        for other in present.values():
            if other.name != mod.name and other.forge_id == mod.forge_id and not are_halves(mod, other):
                raise ConflictError(
                    f"{mod.name} cannot be linked to the same Forge mod as {other.name}. "
                    f"Only the server part and the client part of one mod can share a link."
                )


def _answer(mod: ModInfo, message: str, answer: str) -> Step:
    """Return the step recording ``answer``; older versions read its link and state as well."""
    state = ModState.ENABLED if mod.state in ACTIVE_STATES else ModState.DISABLED
    return Step(message=message, trailers={**build_trailers(replace(mod, state=state)), TRAILER_MOD_LINK: answer})


def _record(repo: Repo, commits: Sequence[CommitInfo], steps: Sequence[Step]) -> None:
    if steps:
        repo.move_head(store_steps(repo, commits[0].hash, steps)[-1])
        repo.tidy()
