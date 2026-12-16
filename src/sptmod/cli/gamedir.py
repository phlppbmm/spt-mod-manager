"""The ``version`` and ``init`` commands: putting a game directory under sptmod."""

from pathlib import Path
from typing import Annotated

import typer

from sptmod import __version__
from sptmod.cli.base import DATE_FORMAT as _DATE_FORMAT
from sptmod.cli.base import SHORT_HASH_LENGTH as _SHORT_HASH_LENGTH
from sptmod.cli.base import app, confirmed, console
from sptmod.cli.base import handled as _handled
from sptmod.core import services
from sptmod.core.errors import GitError, SptVersionUnknownError


@app.command()
def version() -> None:
    """Print the sptmod version."""
    typer.echo(f"sptmod {__version__}")


@app.command()
def init(
    path: Annotated[
        Path | None,
        typer.Argument(help="SPT game directory (default: current directory)."),
    ] = None,
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Adopt pre-existing mods without asking."),
    ] = False,
    spt_version: Annotated[
        str | None,
        typer.Option(
            "--spt-version",
            help="SPT version to record when it cannot be detected.",
        ),
    ] = None,
) -> None:
    """Set up an SPT installation and record the state it is in."""
    game_dir = path or Path.cwd()
    with _handled():
        try:
            result = services.init_game_dir(
                game_dir, adopt=yes, spt_version=spt_version
            )
        except SptVersionUnknownError:
            result = services.init_game_dir(
                game_dir, adopt=yes, spt_version=_ask_spt_version()
            )
        for warning in result.warnings:
            console.print(f"warning: {warning}", markup=False)
        console.print(
            f"initialized SPT {result.spt_version} "
            f"at {result.commit[:_SHORT_HASH_LENGTH]}",
            markup=False,
        )
        console.print(str(result.game_dir), markup=False)
        console.print(
            "The folder as it is right now is recorded. 'sptmod restore-setup' goes "
            "back to this state; nothing earlier can be restored.",
            markup=False,
        )
        for mod in result.adopted:
            console.print(f"adopted {mod.name} {mod.version}".rstrip(), markup=False)
        for refused in result.not_adopted:
            console.print(f"not adopted: {refused.path.as_posix()} ({refused.reason})", markup=False)
        if yes:
            return
        for mod_path in result.pre_existing_mods:
            _adopt_pre_existing(result.game_dir, mod_path)


def _ask_spt_version() -> str:
    """Ask for the SPT version the detection could not determine."""
    console.print(
        "the SPT version of this installation cannot be detected", markup=False
    )
    answer: str = typer.prompt("SPT version (for example 4.1.2)")
    return answer


def _adopt_pre_existing(game_dir: Path, mod_path: Path) -> None:
    if not typer.confirm(
        f"adopt pre-existing mod {mod_path.as_posix()}?", default=True
    ):
        console.print(
            f"left as it is, run 'sptmod adopt {mod_path.as_posix()}' later",
            markup=False,
        )
        return
    result = services.adopt_mod(game_dir, mod_path)
    console.print(
        f"adopted {result.mod.name} {result.mod.version}".rstrip()
        + f" ({len(result.files)} files)"
        + f" as {result.mod.commit[:_SHORT_HASH_LENGTH]}",
        markup=False,
    )


@app.command("restore-setup")
def restore_setup(
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Go back without asking.")
    ] = False,
) -> None:
    """Go back to the state the game directory had when it was set up."""
    with _handled():
        plan = services.plan_restore_setup(Path.cwd())
        if not plan.available:
            raise GitError(plan.reason)
        if not yes and not _confirm_restore(plan):
            raise typer.Abort()
        result = services.restore_setup(Path.cwd())
        for backup in result.backups:
            console.print(f"copied profile to {backup.as_posix()}", markup=False)
        if result.notice:
            console.print(f"notice: {result.notice}", markup=False)
        console.print(f"the game folder is as it was at setup, with SPT {result.version}", markup=False)


def _confirm_restore(plan: services.RestoreSetupPlan) -> bool:
    """Name everything that changes and ask whether to go ahead."""
    for title, names in (
        ("mods that go", plan.mods_removed),
        ("mods that come back", plan.mods_restored),
        ("profiles that change, after a copy is made", [profile.stem for profile in plan.profiles]),
        ("profiles that go, after a copy is made", [profile.stem for profile in plan.profiles_removed]),
    ):
        if names:
            console.print(f"{title}: {', '.join(names)}", markup=False)
    made = f" from {plan.date.strftime(_DATE_FORMAT)}" if plan.date else ""
    return confirmed(
        f"Go back to the state at setup{made}? Mods, settings, profiles and the "
        f"SPT version become what they were then"
    )
