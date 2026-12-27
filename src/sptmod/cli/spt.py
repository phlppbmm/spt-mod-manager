"""The ``spt`` command group: listing, updating and downgrading the SPT version."""

from pathlib import Path
from typing import Annotated

import typer
from rich.table import Table

from sptmod.cli.base import DATE_FORMAT as _DATE_FORMAT
from sptmod.cli.base import confirmed as _confirmed
from sptmod.cli.base import console, spt_app
from sptmod.cli.base import handled as _handled
from sptmod.cli.base import report_progress as _report_progress
from sptmod.core import services
from sptmod.core.errors import GitError, SptReleaseUnavailableError
from sptmod.core.sptrelease.apply import compare_versions, new_installation_reason

# What a version change is refused with when the release source answered and
# published nothing this installation could change to.
NO_RELEASES = "There are no SPT releases this installation can change to."


def _spt_table(releases: services.SptReleaseList) -> Table:
    table = Table(
        title=f"SPT releases (installed: {releases.current_version or 'unknown'})"
    )
    for column in ("Version", "EFT build", "Released", "State", "Download"):
        table.add_column(column)
    for release in releases.releases:
        table.add_row(
            release.version,
            release.client_build,
            release.published_at.strftime(_DATE_FORMAT),
            _release_state(release),
            "yes" if release.downloadable else "no",
        )
    return table


def _release_state(release: services.SptReleaseInfo) -> str:
    """Describe how ``release`` stands to the installed version."""
    if release.installed:
        return "installed"
    if release.new_installation_reason:
        return "new installation"
    return "newer" if release.newer else "older"


def _print_spt_result(result: services.SptApplyResult) -> None:
    """Report the version change and what it means for the installed mods."""
    if not result.commit:
        console.print(
            f"SPT {result.version} is already in place, nothing changed",
            markup=False,
        )
        return
    console.print(
        f"SPT is now {result.version} ({len(result.files)} files)", markup=False
    )
    console.print(
        "mods made for the old version may no longer fit; check them with "
        "'sptmod update --check'",
        markup=False,
    )


def _confirm_spt_change(wanted: str, current: str, yes: bool) -> None:
    """Ask before the version changes, naming the safety copy in plain words."""
    if yes:
        return
    change = (
        f"install SPT {current} again"
        if current and compare_versions(wanted, current) == 0
        else f"change SPT from {current or 'the installed version'} to {wanted}"
    )
    if not _confirmed(
        f"{change}? "
        "Your profiles, settings and installed mods stay as they are, and the "
        "current state of the game folder is secured first, so you can go back"
    ):
        raise typer.Abort()


def _confirm_spt_undo(yes: bool) -> None:
    """Ask before the last SPT change is taken back, saying which one that is.

    Raises:
        GitError: there is nothing to undo.
    """
    if yes:
        return
    plan = services.plan_spt_undo(Path.cwd())
    if not plan.available:
        raise GitError(plan.reason)
    made = f", a change from {plan.date.strftime(_DATE_FORMAT)}" if plan.date else ""
    if not _confirmed(
        f"Undo the last SPT change? SPT goes back from "
        f"{plan.from_version or 'the installed version'} to "
        f"{plan.to_version or 'the version before it'}{made}. sptmod secures "
        f"the current state of your game folder first"
    ):
        raise typer.Abort()


def _spt_releases(wanted: str, newer: bool) -> services.SptReleaseList:
    """Return the release list, refusing ``wanted`` in the wrong direction.

    Another major version is refused in both directions, before anything is asked.
    The installed version counts as an update to itself, which brings lost files back.
    While the installed version cannot be read there is nothing to compare
    against, so both directions are allowed. Only an empty list refuses the
    change -- there is nothing to resolve the wanted version against then --
    and it refuses with why the list is empty: the source failure when there
    was one, and otherwise that this installation has nothing to change to. A
    listing that was downloaded earlier is a list like any other and changes
    nothing here; a release missing from it is looked for at the source by
    :func:`services.apply_spt_release` itself.
    """
    releases = services.list_spt_releases(Path.cwd())
    reason = new_installation_reason(wanted, releases.current_version)
    if reason:
        raise SptReleaseUnavailableError(reason)
    if not releases.releases:
        raise SptReleaseUnavailableError(releases.notice or NO_RELEASES)
    if not releases.current_version:
        return releases
    order = compare_versions(wanted, releases.current_version)
    installed = releases.current_version
    if newer and order < 0:
        raise typer.BadParameter(
            f"SPT {wanted} is not newer than the installed {installed}; "
            f"go back to it with 'sptmod spt downgrade'"
        )
    if not newer and order >= 0:
        raise typer.BadParameter(
            f"SPT {wanted} is not older than the installed {installed}; "
            f"{'install it again' if order == 0 else 'move up to it'} with 'sptmod spt update'"
        )
    return releases


def _released_version(wanted: str, releases: services.SptReleaseList) -> str:
    """Return the published version ``wanted`` names, or ``wanted`` when none does.

    The version a player types can be shorter than the published one, and the
    mods are judged against the version that will actually be put in place.
    """
    return next(
        (
            release.version
            for release in releases.releases
            if compare_versions(release.version, wanted) == 0
        ),
        wanted,
    )


def _report_mod_check(version: str) -> None:
    """Name the installed mods that stand against the change to ``version``."""
    report = services.check_spt_compatibility(Path.cwd(), version)
    if not report.checked:
        console.print(report.notice, markup=False)
        return
    if report.incompatible:
        console.print(
            f"these installed mods have no version for SPT {version}: "
            f"{', '.join(report.incompatible)}",
            markup=False,
        )
    if report.skipped:
        console.print(
            f"these installed mods could not be checked against SPT {version}: "
            f"{', '.join(report.skipped)}",
            markup=False,
        )


def _change_spt_version(
    wanted: str, newer: bool, yes: bool, allow_incompatible_mods: bool
) -> None:
    """Confirm and then put the SPT version ``wanted`` into the game directory."""
    releases = _spt_releases(wanted, newer)
    _report_mod_check(_released_version(wanted, releases))
    _confirm_spt_change(wanted, releases.current_version, yes)
    _print_spt_result(
        services.apply_spt_release(
            Path.cwd(),
            wanted,
            _report_progress,
            allow_incompatible_mods=allow_incompatible_mods,
        )
    )


@spt_app.command("list")
def spt_list(
    refresh: Annotated[
        bool,
        typer.Option(
            "--refresh",
            help="Fetch the release list again instead of using the stored one.",
        ),
    ] = False,
) -> None:
    """List the SPT versions the game directory can change to."""
    with _handled():
        releases = services.list_spt_releases(Path.cwd(), refresh=refresh)
        console.print(_spt_table(releases))
        console.print(
            f"installed Escape from Tarkov build: {releases.client_build or 'unknown'}",
            markup=False,
        )
        if not releases.source_ok:
            console.print(releases.notice, markup=False)


@spt_app.command("update")
def spt_update(
    spt_version: Annotated[
        str, typer.Argument(metavar="VERSION", help="SPT version to change to.")
    ],
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Change the version without asking.")
    ] = False,
    allow_incompatible_mods: Annotated[
        bool,
        typer.Option(
            "--allow-incompatible-mods",
            help="Change the version even when installed mods have no version for it.",
        ),
    ] = False,
) -> None:
    """Change the game directory to a newer SPT version, or install the same one again."""
    with _handled():
        _change_spt_version(
            spt_version,
            newer=True,
            yes=yes,
            allow_incompatible_mods=allow_incompatible_mods,
        )


@spt_app.command("downgrade")
def spt_downgrade(
    spt_version: Annotated[
        str | None,
        typer.Argument(
            metavar="[VERSION]",
            help="SPT version to go back to; default: undo the last change.",
        ),
    ] = None,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Change the version without asking.")
    ] = False,
    allow_incompatible_mods: Annotated[
        bool,
        typer.Option(
            "--allow-incompatible-mods",
            help=(
                "Change the version even when installed mods have no version "
                "for it; without VERSION there is nothing to check, so it does "
                "nothing there."
            ),
        ),
    ] = False,
) -> None:
    """Go back to an older SPT version, or undo the last SPT change."""
    with _handled():
        if spt_version is None:
            _confirm_spt_undo(yes)
            _print_spt_result(services.revert_spt_update(Path.cwd()))
            return
        _change_spt_version(
            spt_version,
            newer=False,
            yes=yes,
            allow_incompatible_mods=allow_incompatible_mods,
        )
