"""The ``new`` command group: creating an SPT installation from the player's own game."""

import shlex
from pathlib import Path
from typing import Annotated, Final

import typer
from rich.table import Table

from sptmod.cli.base import confirmed as _confirmed
from sptmod.cli.base import console, error_console, new_app
from sptmod.cli.base import handled as _handled
from sptmod.cli.base import report_progress as _report_progress
from sptmod.core import services
from sptmod.core.errors import ClientBuildMismatchError, InstallationTargetError, LiveClientError, SptmodError

NO_GAMES: Final = "No Escape from Tarkov was found on this computer."
INTERRUPTED: Final = 130


def _gigabytes(size: int) -> str:
    return f"{size / 1e9:.1f} GB"


def _fit(game: services.LiveClient) -> str:
    """Say whether ``game`` fits the newest SPT release, or why that is unknown."""
    try:
        return services.plan_new_installation(game.path).message
    except SptmodError as error:
        return str(error)


def _chosen_game(game: Path | None) -> Path:
    """Return ``game``, or the only one on this computer when none was named.

    Raises:
        LiveClientError: there is no single game to take.
    """
    if game is not None:
        return game
    found = services.find_live_clients()
    if len(found) == 1:
        return found[0].path
    if not found:
        raise LiveClientError(f"{NO_GAMES} Name its folder with --game.")
    raise LiveClientError(
        f"Several games were found. Name the one to use with --game: {', '.join(str(game.path) for game in found)}"
    )


def _print_plan(plan: services.NewInstallationPlan) -> None:
    """Show what would happen and what it takes."""
    console.print(f"game: {plan.source.path} ({plan.source.version})", markup=False)
    console.print(f"new installation: {plan.target}", markup=False)
    console.print(plan.message, markup=False)
    if plan.continues:
        console.print("continues the unfinished installation in that folder", markup=False)
    for number, step in enumerate(plan.steps, 1):
        size = f" (about {_gigabytes(step.size)})" if step.size else ""
        console.print(f"{number}. {step.title}{size}", markup=False)
    if plan.shares_data:
        console.print("the copy shares its data with your game and takes almost no space", markup=False)
    console.print(
        f"space: about {_gigabytes(plan.needed_space)} needed, {_gigabytes(plan.free_space)} free", markup=False
    )
    for warning in plan.warnings:
        console.print(f"warning: {warning}", markup=False)


def _confirm(plan: services.NewInstallationPlan, yes: bool) -> None:
    """Stop unless ``plan`` can start and the player wants it to.

    Raises:
        ClientBuildMismatchError: the game cannot be used for the release.
        InstallationTargetError: something else stands in the way.
    """
    if not plan.ready:
        # Then it is the game that stands in the way, not the folder.
        raise (ClientBuildMismatchError if plan.problem == plan.message else InstallationTargetError)(plan.problem)
    if not yes and not _confirmed("start? Your own game is only read and stays as it is"):
        raise typer.Abort()


@new_app.command("games")
def new_games() -> None:
    """List the games on this computer a new installation can be made from."""
    with _handled():
        games = services.find_live_clients()
        if not games:
            console.print(f"{NO_GAMES} Name its folder with 'sptmod new create TARGET --game PATH'.", markup=False)
            return
        table = Table(title="Escape from Tarkov on this computer")
        for column in ("Folder", "Found by", "Version", "Size", "Newest SPT"):
            table.add_column(column, overflow="fold")
        for game in games:
            table.add_row(str(game.path), game.origin, game.version, _gigabytes(game.size), _fit(game))
        console.print(table)


@new_app.command("create")
def new_create(
    target: Annotated[
        Path, typer.Argument(metavar="TARGET", help="New or empty folder, or the one of an unfinished installation.")
    ],
    game: Annotated[
        Path | None, typer.Option("--game", help="Folder of your own game; default: the only one found.")
    ] = None,
    spt_version: Annotated[
        str | None, typer.Option("--spt-version", help="SPT version to install; default: the newest one.")
    ] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Start without asking.")] = False,
) -> None:
    """Create a new SPT installation in TARGET, or continue an unfinished one."""
    with _handled():
        plan = services.plan_new_installation(_chosen_game(game), target, spt_version)
        _print_plan(plan)
        _confirm(plan, yes)
        folder = plan.target or target
        try:
            result = services.create_new_installation(plan.source.path, folder, plan.spt_version, _report_progress)
        except KeyboardInterrupt:
            command = [
                "sptmod", "new", "create", str(folder),
                "--game", str(plan.source.path), "--spt-version", plan.spt_version,
            ]
            error_console.print(
                f"stopped; continue with: {shlex.join(command)}", markup=False, soft_wrap=True
            )
            raise typer.Exit(INTERRUPTED) from None
        for warning in result.warnings:
            console.print(f"warning: {warning}", markup=False)
        console.print(f"SPT {result.spt_version} is ready in {result.game_dir}", markup=False)


@new_app.command("cancel")
def new_cancel(
    target: Annotated[Path, typer.Argument(metavar="TARGET", help="Folder the new installation is created in.")],
) -> None:
    """Stop the creation of a new installation; it can be continued later."""
    with _handled():
        console.print(services.cancel_new_installation(target).message, markup=False)
