"""The hidden ``watch`` command that waits for a running game to close."""

from pathlib import Path
from typing import Annotated

import typer

from sptmod.cli.base import app
from sptmod.core.launch import watch_game


@app.command(hidden=True)
def watch(
    path: Annotated[Path, typer.Argument(help="The game directory.")],
) -> None:
    """Wait until the game closes, then clean up after it.

    The packaged program starts itself this way, because it cannot run
    ``python -m sptmod.watch``. Not for interactive use.
    """
    watch_game(path)
