"""The link commands: which mod of the Forge an installed mod is."""

from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Final

import typer
from rich.table import Table

from sptmod.cli.base import GENERIC_EXIT_CODE, app, console, error_console
from sptmod.cli.base import confirmed as _confirmed
from sptmod.cli.base import handled as _handled
from sptmod.core import services

_REASONS: Final = {"identifier": "same identifier", "name": "similar name"}


def _suggestion_table(suggestions: Sequence[services.LinkSuggestion]) -> Table:
    table = Table(title="mods without a link to the Forge")
    for column in ("Mod", "Installed", "Looks like", "Author", "Latest", "Why", "Forge ID", "Clear"):
        table.add_column(column)
    for suggestion in suggestions:
        for candidate in suggestion.candidates:
            table.add_row(
                suggestion.name,
                suggestion.installed_version,
                candidate.name,
                candidate.author,
                candidate.latest_version,
                _REASONS[candidate.reason],
                str(candidate.mod_id),
                "yes" if suggestion.clear else "no",
            )
    return table


@app.command()
def links() -> None:
    """Show which mods are not linked to the Forge and what they look like."""
    with _handled():
        found = services.suggest_links(Path.cwd())
    if found.suggestions:
        console.print(_suggestion_table(found.suggestions))
    else:
        console.print(found.notice or "no suggestions", markup=False)


@app.command()
def link(
    name: Annotated[
        str | None, typer.Argument(help="Mod name (case-insensitive).")
    ] = None,
    forge_id: Annotated[
        int | None,
        typer.Argument(metavar="[FORGE_ID]", help="ID of the mod on the Forge; default: the only suggestion."),
    ] = None,
    all_: Annotated[
        bool, typer.Option("--all", help="Link every mod with a clear suggestion.")
    ] = False,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="With --all, link without confirming.")
    ] = False,
) -> None:
    """Link a mod to the Forge mod it is, so it gets updates."""
    if (name is None) != all_:
        raise typer.BadParameter("pass either a mod name or --all")
    with _handled():
        if name is None:
            _link_clear_ones(yes)
            return
        _link([services.ModLink(name, _only_candidate(name) if forge_id is None else forge_id)])


@app.command()
def unlink(
    name: Annotated[str, typer.Argument(help="Mod name (case-insensitive).")],
) -> None:
    """Take the link of a mod to the Forge away, or stop the suggestions for it."""
    with _handled():
        mod = services.unlink_mod(Path.cwd(), name)
        console.print(f"{mod.name} is not linked to the Forge and gets no updates", markup=False)


def _link_clear_ones(yes: bool) -> None:
    found = services.suggest_links(Path.cwd())
    clear = [suggestion for suggestion in found.suggestions if suggestion.clear]
    if not clear:
        console.print(found.notice or "no mod has a clear suggestion, see: sptmod links", markup=False)
        return
    console.print(_suggestion_table(clear))
    if not yes and not _confirmed("link these mods?"):
        console.print("cancelled", markup=False)
        return
    _link([services.ModLink(suggestion.name, suggestion.candidates[0].mod_id) for suggestion in clear])


def _link(wanted: Sequence[services.ModLink]) -> None:
    for mod in services.link_mods(Path.cwd(), wanted):
        console.print(f"linked {mod.name} to Forge mod {mod.forge_id}", markup=False)


def _only_candidate(name: str) -> int:
    """Return the Forge ID of the only mod ``name`` could be, or end the command saying why not."""
    found = services.suggest_links(Path.cwd())
    suggestion = next(
        (item for item in found.suggestions if item.name == name),
        next((item for item in found.suggestions if item.name.casefold() == name.casefold()), None),
    )
    if suggestion is not None and len(suggestion.candidates) == 1:
        return suggestion.candidates[0].mod_id
    if suggestion is not None:
        console.print(_suggestion_table([suggestion]))
        problem = f"{suggestion.name} could be several mods of the Forge."
    else:
        problem = found.notice or f"there is no suggestion for {name}."
    error_console.print(f'error: {problem} Pass the Forge ID: sptmod link "{name}" FORGE_ID', markup=False)
    raise typer.Exit(GENERIC_EXIT_CODE)
