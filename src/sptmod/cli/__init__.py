"""Command-line interface for sptmod.

The command groups live in sibling modules; importing them here is what
registers their commands on ``app``. The module names sort in the order typer
must print them in ``sptmod --help``.
"""

from sptmod.cli.base import (
    EXIT_CODES,
    GENERIC_EXIT_CODE,
    app,
    callback,
    console,
    error_console,
    local_app,
    main,
    move_app,
    new_app,
    spt_app,
)
from sptmod.cli.gamedir import init, restore_setup, version
from sptmod.cli.links import link, links, unlink
from sptmod.cli.local import local_add, local_install, local_list, local_remove
from sptmod.cli.mods import (
    adopt,
    disable,
    enable,
    files,
    install,
    list_mods,
    remove,
    update,
)
from sptmod.cli.move import move_plan, move_start, move_waiting
from sptmod.cli.new_installation import new_cancel, new_create, new_games
from sptmod.cli.repo import export, import_mods, snapshot, status
from sptmod.cli.reports import check, history
from sptmod.cli.rpc import rpc
from sptmod.cli.sources import browse, search, sync
from sptmod.cli.spt import spt_downgrade, spt_list, spt_update
from sptmod.cli.watch import watch

__all__ = [
    "EXIT_CODES",
    "GENERIC_EXIT_CODE",
    "adopt",
    "app",
    "browse",
    "callback",
    "check",
    "console",
    "disable",
    "enable",
    "error_console",
    "export",
    "files",
    "history",
    "import_mods",
    "init",
    "install",
    "link",
    "links",
    "list_mods",
    "local_add",
    "local_app",
    "local_install",
    "local_list",
    "local_remove",
    "main",
    "move_app",
    "move_plan",
    "move_start",
    "move_waiting",
    "new_app",
    "new_cancel",
    "new_create",
    "new_games",
    "remove",
    "restore_setup",
    "rpc",
    "search",
    "snapshot",
    "spt_app",
    "spt_downgrade",
    "spt_list",
    "spt_update",
    "status",
    "sync",
    "unlink",
    "update",
    "version",
    "watch",
]
