"""A small game folder sptmod is introduced on, and what the tests do with it.

A plain import module, not a pytest plugin. The folder holds one mod of each
kind that matters for the return to setup: a server mod with settings and a
plugin, which are adopted, and a plugin nobody ever adopts.
"""

from pathlib import Path

from game_sequences import MODS, PLUGINS, Files, mod_archive, write_files
from introduction import set_up
from modded_installations import CONFIGS
from spt_installation import SERIES_4_0, build_installation
from sptmod.core import services

GOOD = f"{MODS}/Good"
SETTINGS = f"{GOOD}/config/config.json"
LEFT_ALONE = f"{PLUGINS}/LeftAlone"
PROFILES = "SPT/user/profiles"


def build_game(folder: Path) -> Path:
    """Write the installation into ``folder``, not set up yet, and return it."""
    root = build_installation(folder / "game", SERIES_4_0)
    write_files(
        root,
        {
            f"{GOOD}/package.json": '{"name": "Good", "version": "1.0.0"}',
            f"{GOOD}/mod.js": "code at setup",
            SETTINGS: "settings at setup",
            f"{PLUGINS}/Plugin/plugin.dll": "MZ plugin",
            f"{LEFT_ALONE}/left.dll": "MZ left",
            f"{LEFT_ALONE}/notes.txt": "mine",
            f"{CONFIGS}/good.cfg": "by hand",
        },
    )
    return root


def set_up_partly(root: Path) -> None:
    """Set the folder up with both mods adopted and the third one left alone."""
    set_up(root, adopt=[GOOD, f"{PLUGINS}/Plugin"])


def install_by_force(root: Path, work: Path, name: str, files: Files, *, version: str = "1.0.0") -> None:
    """Install a mod by force, over whatever is in its place."""
    services.install_from_archive(root, mod_archive(work / "archives", name, version, files), force=True)


def recorded_steps(root: Path) -> list[str]:
    """Identify every recorded step of the folder, newest first."""
    return [commit.hash for commit in services.history(root)]
