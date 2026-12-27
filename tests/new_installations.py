"""Shared pieces of the tests that create a whole new SPT installation.

A plain import module, not a pytest plugin. It pairs the synthetic live game of
:mod:`live_clients` with a release that ships everything a real one does, and
says what the finished installation has to contain.
"""

import os
from pathlib import Path

import respx

from fixture_types import MakeArchive
from fixtures_spt import SptReleaseSource, spt5_release_members, spt_release_members
from live_clients import make_live_client

SPT = "5.0.0"
BUILD = 48982
OLDER_BUILD = 46911
NEWER_BUILD = 49581
SERVER = "SPT_Runtime"

# What lies in the game but is never copied.
LEFTOVERS = ("Logs/log_2026.12.27/application.log", "EscapeFromTarkov_Data/globalgamemanagers.bak")

type Contents = dict[str, bytes]


def release_files(version: str = SPT, build: int = BUILD) -> dict[str, str | bytes]:
    """Return the content of a release, with files no list of sptmod knows.

    One of them replaces a file of the game, which spells its folder differently.
    """
    members = (spt5_release_members if version.startswith("5.") else spt_release_members)(version, str(build))
    del members[f"{SERVER}/user/mods/x/package.json"]
    return {
        **members,
        f"{SERVER}/SPTarkov.Server.Core.dll": f"core of {version}",
        f"{SERVER}/SPT.Launcher.Linux": "\x7fELF launcher",
        "BepInEx/config/com.bepis.bepinex.configurationmanager.cfg": f"menu settings of {version}",
        "news/of-this-release.txt": "nothing sptmod knows",
        "escapefromtarkov_data/globalgamemanagers": "managers of SPT",
    }


def offer_release(
    source: SptReleaseSource, make_archive: MakeArchive, version: str = SPT, build: int = BUILD
) -> respx.Route:
    """Publish ``version`` for the game of ``build`` and return its download."""
    return source.offer(make_archive(release_files(version, build), "zip"), version=version, client_build=str(build))


def make_game(folder: Path, build: int = BUILD) -> Path:
    """Build the player's own game of ``build`` in ``folder``."""
    return make_live_client(folder, f"1.3.5.1.{build}")


def contents(root: Path) -> Contents:
    """Return every file below ``root`` except what sptmod itself keeps there."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and not path.relative_to(root).parts[0].startswith((".git", ".sptmod", "sptmod-unfinished"))
    }


def finished_installation(game: Path) -> Contents:
    """Return what a complete installation contains: ``game`` without its leftovers, under the release."""
    copied = {name: content for name, content in contents(game).items() if name not in LEFTOVERS}
    release = {
        name: content.encode() if isinstance(content, str) else content for name, content in release_files().items()
    }
    replaced = release.pop("escapefromtarkov_data/globalgamemanagers")
    return {**copied, **release, "EscapeFromTarkov_Data/globalgamemanagers": replaced}


def unresolved(path: str, *, strict: bool = False) -> str:
    """Take the place of ``os.path.realpath`` and resolve no link, which makes one look like a mounted folder."""
    del strict
    return os.path.abspath(path)


def fingerprint(root: Path) -> dict[str, tuple[int, int, int, bytes]]:
    """Return mode, size, time and content of everything below ``root``."""
    found: dict[str, tuple[int, int, int, bytes]] = {}
    for path in (root, *root.rglob("*")):
        state = os.stat(path)
        content = path.read_bytes() if path.is_file() else b""
        found[path.relative_to(root).as_posix()] = (state.st_mode, state.st_size, state.st_mtime_ns, content)
    return found
