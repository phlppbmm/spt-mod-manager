"""What sptmod looks after in a game directory, as the text of its ignore file."""

import os
from pathlib import Path
from typing import Final

# The runtime directory of an installation, the newer layout first.
RUNTIME_DIR_NAMES: Final[tuple[str, ...]] = ("SPT_Runtime", "SPT")
# What only a folder of SPT 5 and newer has, whose client is built with IL2CPP:
# the code of the game, the BepInEx core made for it and SPT's own plugins.
IL2CPP_CORE_FILE: Final = Path("BepInEx/core/BepInEx.Unity.IL2CPP.dll")
_IL2CPP_MARKS: Final = (Path("GameAssembly.dll"), IL2CPP_CORE_FILE, Path("BepInEx/plugins/sptushonka"))
# How every whitelist sptmod ever wrote starts; any other file is the player's.
WHITELIST_START: Final = b"*\n!.gitignore\n"

# Deviates from the verbatim patterns of HANDOFF §5: "!dir/" only
# re-includes the directory entry itself, while the leading "*" keeps
# matching every file basename at any depth. The "!dir/**" and
# "!dir/*.json" lines re-include the contents that have to stay trackable.
# "BepInEx/patchers/" goes beyond §5 as well: mods such as WTT-CommonLib
# ship patcher DLLs that must be tracked like plugins. The SPT program set
# is tracked too, so an SPT update is one commit and so is its undo:
# "!<runtime>/*" covers the executables, DLLs and JSON files
# directly in the runtime directory, "!<runtime>/SPT_Data/**" the static
# data of the release, "!BepInEx/core/**" the BepInEx runtime, and the four
# anchored root patterns the Doorstop loader and the licences an SPT
# release ships next to it; the leading "/" keeps them in the game root.
# Re-including a directory entry alone tracks nothing, so "user/" and any
# future subdirectory stay invisible until a line re-includes their files.
WHITELIST: Final = """\
*
!.gitignore
!/winhttp.dll
!/doorstop_config.ini
!/.doorstop_version
!/LICENSE-*.txt
!{runtime_dir_name}/
!{runtime_dir_name}/*
!{runtime_dir_name}/SPT_Data/**
{runtime_dir_name}/SPT_Data/**/cache/
{runtime_dir_name}/SPT_Data/**/logs/
{runtime_dir_name}/user/*
!{runtime_dir_name}/user/mods/
!{runtime_dir_name}/user/mods/**
!{runtime_dir_name}/user/profiles/
!{runtime_dir_name}/user/profiles/*.json
{runtime_dir_name}/user/profiles/backups/
!BepInEx/
BepInEx/*
!BepInEx/core/
!BepInEx/core/**
!BepInEx/plugins/
!BepInEx/plugins/**
!BepInEx/config/
!BepInEx/config/**
!BepInEx/patchers/
!BepInEx/patchers/**
"""
# Follows the lines above in a folder of SPT 5: the second proxy DLL, the .NET
# runtime and the zip of Unity libraries. BepInEx unpacks that zip next to it at
# the first start, so nothing else in "unity-libs/" is part of the release. The
# last two lines are for mods: the server prepatchers they come with.
WHITELIST_IL2CPP: Final = """\
!/version.dll
!/dotnet/
!/dotnet/**
!BepInEx/unity-libs/
!BepInEx/unity-libs/*.zip
!{runtime_dir_name}/user/patchers/
!{runtime_dir_name}/user/patchers/**
"""


def is_il2cpp_dir(root: Path) -> bool:
    """Return whether the game directory ``root`` holds SPT 5 or newer.

    Any one trace of the IL2CPP client is enough; no version is asked.
    """
    return any(os.path.exists(root / mark) for mark in _IL2CPP_MARKS)
