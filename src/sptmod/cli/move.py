"""The ``move`` command group: taking profiles and mods over from an older SPT installation."""

import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Final

import typer
from rich.table import Table

from sptmod.cli.base import confirmed as _confirmed
from sptmod.cli.base import console, error_console, move_app
from sptmod.cli.base import handled as _handled
from sptmod.cli.base import report_progress as _report_progress
from sptmod.core import services
from sptmod.core.errors import InvalidPathError, ModNotFoundError, SptmodError
from sptmod.core.old_settings import SETTINGS_STAY

INTERRUPTED: Final = 130
_SOURCE_HELP: Final = "Folder of the older SPT installation; it is only read."


@dataclass(frozen=True)
class _Choice:
    """What the options of ``move start`` say about the profiles and mods to take."""

    without_profiles: list[str]
    no_profiles: bool
    without_mods: list[str]
    no_mods: bool
    with_mods: list[int]
    replaced: list[str]


def _say(text: str) -> None:
    console.print(text, markup=False, soft_wrap=True)


def _label(mod: services.MoveMod) -> str:
    return " + ".join(mod.names)


def _print_plan(plan: services.MovePlan) -> None:
    """Show what can be moved, what cannot and why, and what the player should know."""
    _say(f"from: {plan.source} (SPT {plan.source_version or 'unknown'})")
    _say(f"to:   {Path.cwd()} (SPT {plan.spt_version})")
    if plan.profiles:
        table = Table(title="profiles")
        for column in ("Profile", "Name", "Level", "Side", "State", "Note"):
            table.add_column(column, overflow="fold")
        for profile in plan.profiles:
            table.add_row(
                profile.profile_id, profile.nickname, str(profile.level), profile.side, profile.state, profile.reason
            )
        console.print(table)
    _print_mods(plan.mods)
    _print_unlinked(plan.source, plan.mods)
    for sentence in [plan.notice, *plan.notes]:
        if sentence:
            _say(f"note: {sentence}")


def _print_mods(mods: Sequence[services.MoveMod]) -> None:
    if not mods:
        _say("no mods")
        return
    table = Table(title="mods")
    for column in ("Mod", "Forge ID", "Installed", "New", "State", "Note"):
        table.add_column(column, overflow="fold")
    for mod in mods:
        notes = [mod.reason, "" if mod.enabled else "It is switched off."]
        note = " ".join(filter(None, notes))
        table.add_row(_label(mod), str(mod.forge_id or ""), mod.version, mod.new_version, mod.state, note)
    console.print(table)


def _print_unlinked(source: Path, mods: Sequence[services.MoveMod]) -> None:
    """Say how a mod nobody linked can come along nevertheless."""
    unlinked = [mod for mod in mods if mod.state == "unlinked"]
    for mod in unlinked:
        for candidate in mod.candidates:
            author = f" by {candidate.author}" if candidate.author else ""
            found = f"{candidate.name}{author} {candidate.latest_version}"
            _say(f"{_label(mod)} could be {found}: --with-mod {candidate.mod_id}")
    if unlinked:
        _say(
            f"to take a mod without a link along, run 'sptmod link NAME FORGE_ID' in {source}, "
            f"or pass its ID on the Forge with --with-mod FORGE_ID"
        )


def _chosen_profiles(plan: services.MovePlan, choice: _Choice, yes: bool) -> tuple[list[str], list[str]]:
    """Return the profiles to move and which of them may replace the one in the new installation.

    ``--replace-profile`` answers for the one that was there at the first move.
    One that changed since then is asked about again, so ``--yes`` keeps it.

    One that may not is among the first, so that the result names it as left alone.

    Raises:
        InvalidPathError: an option names a profile the old installation does not have.
    """
    known = {profile.profile_id for profile in plan.profiles}
    unknown = sorted({*choice.without_profiles, *choice.replaced} - known)
    if unknown:
        raise InvalidPathError(f"there is no player profile named {', '.join(unknown)} in {plan.source}")
    if choice.no_profiles:
        return [], []
    left = [profile for profile in plan.profiles if profile.profile_id not in choice.without_profiles]
    replaced = [
        profile.profile_id
        for profile in left
        if (profile.profile_id in choice.replaced and not profile.changed_since_move)
        or (profile.state == "there" and not yes and _may_replace(profile))
    ]
    # One that is the same can be half of an interrupted move, which is undone before anything else.
    return [profile.profile_id for profile in left if profile.state != "unreadable"], replaced


def _may_replace(profile: services.MoveProfile) -> bool:
    return _confirmed(
        f"{profile.profile_id} ({profile.nickname}): {profile.reason} "
        f"Replace it by the old one? A copy is kept in the backups folder",
        default=False,
    )


def _chosen_mods(plan: services.MovePlan, choice: _Choice) -> list[int]:
    """Return the Forge IDs of the mods to install.

    Raises:
        ModNotFoundError: an option names a mod the old installation does not have.
    """
    without = {text.casefold() for text in choice.without_mods}
    known = {word for mod in plan.mods for word in _words(mod)}
    if unknown := sorted(without - known):
        raise ModNotFoundError(f"there is no mod {', '.join(unknown)} in {plan.source}")
    ready = [
        mod.forge_id
        for mod in plan.mods
        if mod.forge_id and mod.state == "ready" and mod.enabled and without.isdisjoint(_words(mod))
    ]
    return list(dict.fromkeys([*([] if choice.no_mods else ready), *choice.with_mods]))


def _words(mod: services.MoveMod) -> set[str]:
    """Return what a player can call ``mod``."""
    return {*(name.casefold() for name in mod.names), str(mod.forge_id or _label(mod))}


def _print_result(plan: services.MovePlan, result: services.MoveResult, said: set[str]) -> None:
    """Say what one call moved, what it did not and what the player has to redo.

    ``said`` are the messages the player knows; every call repeats the ones about the launcher.
    """
    for profile_id in result.profiles:
        _say(f"moved profile {profile_id}")
    for profile_id in result.profiles_kept:
        _say(
            f"left profile {profile_id} alone, the new installation has it with other content; "
            f"to be asked whether to replace it, run the command without --yes"
        )
    for backup in result.backups:
        _say(f"kept a copy of the replaced profile in {backup}")
    for mod in result.mods:
        _say(f"moved {mod.name} {mod.version}")
    for message in result.messages:
        if message not in said:
            _say(f"note: {message}")
    said.update(result.messages)
    moved = {mod.forge_id for mod in result.mods}
    for mod in plan.mods:
        if mod.settings and not moved.isdisjoint([mod.forge_id, *(found.mod_id for found in mod.candidates)]):
            _say(f"set {_label(mod)} up again; your old settings are in {plan.source}:")
            for file in mod.settings:
                _say(f"  {file}")
    for failure in result.failed:
        error_console.print(f"not moved: {failure.name}: {failure.reason}", markup=False, soft_wrap=True)


def _print_waiting(waiting: services.WaitingMods) -> None:
    if waiting.source is None:
        _say("nothing was moved into this installation")
    elif not waiting.mods:
        _say("every mod of the old installation is here")
    else:
        _say(f"not here yet from {waiting.source} (SPT {waiting.source_version or 'unknown'}):")
        _print_mods(waiting.mods)
    if waiting.notice:
        _say(f"note: {waiting.notice}")


@move_app.command("plan")
def move_plan(source: Annotated[Path, typer.Argument(metavar="SOURCE", help=_SOURCE_HELP)]) -> None:
    """Show what can be moved from SOURCE into the current folder."""
    with _handled():
        _print_plan(services.plan_move(Path.cwd(), source, _report_progress))


@move_app.command("start")
def move_start(
    source: Annotated[Path, typer.Argument(metavar="SOURCE", help=_SOURCE_HELP)],
    without_profile: Annotated[
        list[str] | None, typer.Option(metavar="ID", help="Leave this profile out; repeatable.")
    ] = None,
    no_profiles: Annotated[bool, typer.Option("--no-profiles", help="Move no profile.")] = False,
    without_mod: Annotated[
        list[str] | None, typer.Option(metavar="NAME_OR_ID", help="Leave this mod out; repeatable.")
    ] = None,
    no_mods: Annotated[
        bool, typer.Option("--no-mods", help="Move no mod but the ones named with --with-mod.")
    ] = False,
    with_mod: Annotated[
        list[int] | None,
        typer.Option(metavar="FORGE_ID", help="Take this mod too: switched off or not linked; repeatable."),
    ] = None,
    replace_profile: Annotated[
        list[str] | None,
        typer.Option(metavar="ID", help="Replace this profile in the new installation, keeping a copy; repeatable."),
    ] = None,
    share_prefix: Annotated[
        bool, typer.Option("--share-prefix", help="Use the Wine prefix of the old installation.")
    ] = False,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Start without asking; never replaces a profile by itself.")
    ] = False,
) -> None:
    """Move profiles and mods from SOURCE into the current folder, or go on doing it."""
    choice = _Choice(
        without_profile or [], no_profiles, without_mod or [], no_mods, with_mod or [], replace_profile or []
    )
    with _handled():
        plan = services.plan_move(Path.cwd(), source, _report_progress)
        _print_plan(plan)
        mods = _chosen_mods(plan, choice) if plan.checked else []
        profiles, replaced = _chosen_profiles(plan, choice, yes)
        staying = {
            profile.profile_id
            for profile in plan.profiles
            if profile.state == "same" or (profile.state == "there" and profile.profile_id not in replaced)
        }
        if not yes and not _confirmed(
            f"move {len(set(profiles) - staying)} profile(s) and {len(mods)} mod(s)? The old installation is only read"
        ):
            raise typer.Abort
        try:
            # One call for the profiles and one per mod, so what is done is said before anything can go wrong.
            result = services.apply_move(Path.cwd(), source, profiles, (), replaced, share_prefix, _report_progress)
            said = set[str]()
            _print_result(plan, result, said)
            said.add(SETTINGS_STAY)
            replaced = []
            for number, mod_id in enumerate(mods, 1):
                _say(f"mod {number} of {len(mods)}")
                result = services.apply_move(Path.cwd(), source, mods=[mod_id], progress=_report_mod)
                _print_result(plan, result, said)
        except (KeyboardInterrupt, SptmodError) as error:
            command = _command_to_continue(source, choice, replaced, share_prefix)
            error_console.print(f"stopped; continue with: {command}", markup=False, soft_wrap=True)
            if isinstance(error, SptmodError):
                raise
            raise typer.Exit(INTERRUPTED) from None
        if not plan.checked:
            _say(f"no mod was moved: {plan.notice} Run the same command again later.")
        _print_waiting(services.list_waiting_mods(Path.cwd()))


def _report_mod(step: str, percent: int, message: str) -> None:
    """Print the progress of one mod; the step before it only looks at the profiles again."""
    if step != "profiles":
        _report_progress(step, percent, message.replace(" (1 of 1)", ""))


def _command_to_continue(source: Path, choice: _Choice, replaced: Sequence[str], share_prefix: bool) -> str:
    """Return the command that goes on with what the player chose."""
    options = [
        *(part for profile_id in choice.without_profiles for part in ("--without-profile", profile_id)),
        *(["--no-profiles"] if choice.no_profiles else []),
        *(part for mod in choice.without_mods for part in ("--without-mod", mod)),
        *(["--no-mods"] if choice.no_mods else []),
        *(part for mod_id in choice.with_mods for part in ("--with-mod", str(mod_id))),
        *(part for profile_id in replaced for part in ("--replace-profile", profile_id)),
        *(["--share-prefix"] if share_prefix else []),
    ]
    return shlex.join(["sptmod", "move", "start", str(source), *options, "--yes"])


@move_app.command("waiting")
def move_waiting() -> None:
    """Show which mods of the old installation are not in the current folder yet."""
    with _handled():
        _print_waiting(services.list_waiting_mods(Path.cwd()))
