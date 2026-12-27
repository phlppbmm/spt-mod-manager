"""Game folders set up by sptmod versions that did not track all program files.

Both file lists below are what those versions wrote to ``.gitignore``, taken
from the history of ``src/sptmod/core/repo.py``. Real git builds the rest, so
the folder is in the state such an installation has before its first contact
with the version under test.
"""

import subprocess
from dataclasses import dataclass

from blackbox.driver import Sptmod
from blackbox.errors import HarnessError

_MODS_AND_PROFILES = """\
{runtime}/user/*
!{runtime}/user/mods/
!{runtime}/user/mods/**
!{runtime}/user/profiles/
!{runtime}/user/profiles/*.json
{runtime}/user/profiles/backups/
!BepInEx/
BepInEx/*
!BepInEx/plugins/
!BepInEx/plugins/**
!BepInEx/config/
!BepInEx/config/**
!BepInEx/patchers/
!BepInEx/patchers/**
"""


@dataclass(frozen=True)
class OlderVersion:
    """What an older sptmod tracked: the text of its ``.gitignore``."""

    whitelist: str


# Before commit e704852: mods, profiles and configs, but nothing of SPT itself
# except its plugins.
WITHOUT_PROGRAMS = OlderVersion(
    """\
*
!.gitignore
!{runtime}/
{runtime}/*
!{runtime}/user/
"""
    + _MODS_AND_PROFILES
)

# Between commits e704852 and 471e845: the server too, but neither
# BepInEx/core nor the loader in the game root.
WITHOUT_LOADER = OlderVersion(
    """\
*
!.gitignore
!{runtime}/
!{runtime}/*
!{runtime}/SPT_Data/**
{runtime}/SPT_Data/**/cache/
{runtime}/SPT_Data/**/logs/
"""
    + _MODS_AND_PROFILES
)

# Since commit 471e845: all of SPT.
_WIDENED = OlderVersion(
    """\
*
!.gitignore
!/winhttp.dll
!/doorstop_config.ini
!/.doorstop_version
!/LICENSE-*.txt
!{runtime}/
!{runtime}/*
!{runtime}/SPT_Data/**
{runtime}/SPT_Data/**/cache/
{runtime}/SPT_Data/**/logs/
"""
    + _MODS_AND_PROFILES.replace("BepInEx/*\n", "BepInEx/*\n!BepInEx/core/\n!BepInEx/core/**\n")
)


def set_up(sptmod: Sptmod, older: OlderVersion) -> None:
    """Set up the unmodded game folder of ``sptmod`` the way ``older`` did.

    Raises:
        HarnessError: git failed.
    """
    game = sptmod.game
    version = game.layout.spt_version
    _git(sptmod, "init", "--quiet")
    _git(sptmod, "config", "user.name", "sptmod")
    _git(sptmod, "config", "user.email", "sptmod@localhost")
    _track(sptmod, older)
    message = f"chore: clean SPT {version}\n\nSpt-Version: {version}\n"
    _git(sptmod, "commit", "--quiet", "--message", message)


def record_untracked_programs(sptmod: Sptmod) -> None:
    """Record the program files :func:`set_up` left out, as the first operation after it did.

    From commit e704852 on, that operation widened the ``.gitignore`` and put
    it and every program file that became visible into one commit with the
    subject an SPT change made outside sptmod gets as well. That commit adds
    the files, so taking it back deletes them.

    Raises:
        HarnessError: git failed, or no program file was left to record.
    """
    _track(sptmod, _WIDENED)
    _git(sptmod, "commit", "--quiet", "--message", "snapshot: game files updated")
    added = _git(sptmod, "show", "--format=", "--name-only", "--diff-filter=A", "HEAD").splitlines()
    if "winhttp.dll" not in added or _git(sptmod, "status", "--porcelain"):
        raise HarnessError(f"the commit is not the one an older sptmod made; it adds {added}")


# How an sptmod before SPT 5.0 took the client files of SPT for mods.
SPT_AS_MODS = {
    "sptushonka": "BepInEx/plugins/sptushonka",
    "sptushonka-prepatch": "BepInEx/patchers/sptushonka-prepatch.dll",
}


def set_up_unaware_of_spt5(sptmod: Sptmod) -> None:
    """Set up the unmodded SPT 5 game of ``sptmod`` the way versions before SPT 5.0 did, adopting all they found.

    They recorded the state at setup, but not the files new in SPT 5, and took
    SPT's own client files for mods.

    Raises:
        HarnessError: git failed.
    """
    set_up(sptmod, _WIDENED)
    _git(sptmod, "rm", "--quiet", "--cached", ".gitignore")
    tree = _git(sptmod, "write-tree").strip()
    state = _git(sptmod, "commit-tree", tree, "-m", "setup: state of the game folder\n\nSpt-Version: 5.0.0")
    _git(sptmod, "update-ref", "refs/sptmod/introduction", state.strip())
    _git(sptmod, "add", ".gitignore")
    _git(sptmod, "rm", "--quiet", "--cached", "-r", *SPT_AS_MODS.values())
    _git(sptmod, "commit", "--quiet", "--amend", "--no-edit")
    for name, place in SPT_AS_MODS.items():
        _git(sptmod, "add", place)
        trailers = {
            "Mod": name,
            "Mod-Version": "5.0.0",
            "Mod-Type": "client",
            "Mod-State": "installed",
            "Mod-Source": place,
        }
        body = "\n".join(f"{key}: {value}" for key, value in trailers.items())
        _git(sptmod, "commit", "--quiet", "--message", f"mod: {name} 5.0.0\n\n{body}\n")


def _track(sptmod: Sptmod, version: OlderVersion) -> None:
    whitelist = version.whitelist.replace("{runtime}", sptmod.game.layout.runtime)
    sptmod.game.path(".gitignore").write_text(whitelist, encoding="utf-8")
    _git(sptmod, "add", "--all")


def _git(sptmod: Sptmod, *arguments: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(sptmod.game.root), *arguments],
        env=sptmod.environment.variables(),
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode:
        raise HarnessError(f"git {' '.join(arguments)}: {done.stderr}")
    return done.stdout
