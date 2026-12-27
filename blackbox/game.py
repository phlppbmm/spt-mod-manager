"""Synthetic game folders for SPT 4.0 (``SPT/``), 4.1 and 5.0 (``SPT_Runtime/``).

:func:`build_game` writes an unmodded installation that has been played once:
the program files of the SPT release, the game itself, a profile, configs, and
the logs and caches sptmod has to leave alone. :meth:`GameFolder.place` puts a
mod in by hand, the way a player without sptmod does.
"""

import json
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from blackbox.archives import ModBuild, library, zip_archive
from blackbox.client_files import ORIGINALS, patch_files
from blackbox.layouts import CONFIG_ROOT, SPT_41, Layout
from blackbox.pe import build_executable
from blackbox.snapshot import Tree

DEFAULT_PROFILE_ID = "68a1f0c2d4e5b6a7c8d9e0f1"

# IDs of the synthetic vanilla database. They are the real ones, because IDs
# are 24 hexadecimal digits and tools tell them apart by that shape.
VANILLA_STASH_TEMPLATE = "566abbc34bdc2d92178b4576"
VANILLA_ROUBLES = "5449016a4bdc2d6f028b456f"
VANILLA_RIFLE = "5447a9cd4bdc2dbd208b4567"
VANILLA_TRADER = "54cb50c76803fa8b248b4571"
VANILLA_QUEST = "5936d90786f7742b1420ba5b"
VANILLA_RECIPE = "5d6fb2c086f77449da599c24"
VANILLA_ACHIEVEMENT = "65141c30ec10ff011f17cc3b"


@dataclass(frozen=True)
class GameFolder:
    """One synthetic installation on disk."""

    root: Path
    layout: Layout

    def path(self, relative: str) -> Path:
        """Return the absolute path of a game-relative one."""
        return self.root / relative

    def mod_file(self, archive_path: str) -> Path:
        """Return the absolute path of a mod file named by its archive path."""
        return self.root / self.layout.installed_path(archive_path)

    def write(self, files: Mapping[str, bytes], *, executable: Collection[str] = ()) -> None:
        """Write ``files``, keyed by game-relative path, the ``executable`` ones runnable."""
        for relative, content in files.items():
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            target.chmod(0o755 if relative in executable else 0o644)

    def place(self, *mods: ModBuild) -> None:
        """Install ``mods`` by hand, without sptmod."""
        for mod in mods:
            self.write(mod.installed(self.layout), executable=mod.programs(self.layout))

    def write_profile(self, document: Mapping[str, object], profile_id: str = DEFAULT_PROFILE_ID) -> Path:
        """Store ``document`` as the player profile ``profile_id`` and return its path."""
        relative = f"{self.layout.profiles}/{profile_id}.json"
        self.write({relative: _json(document)})
        return self.root / relative

    def tree(self) -> Tree:
        """Capture every file of the installation, sptmod's bookkeeping left out."""
        return Tree.capture(self.root)


def build_game(root: Path, layout: Layout = SPT_41, *, readable_version: bool = True) -> GameFolder:
    """Write an unmodded installation of ``layout`` into the new folder ``root``.

    Args:
        root: The game folder to create; its parents are created as well.
        layout: The layout and SPT version to build.
        readable_version: Whether the server executable carries its version;
            without it sptmod has to ask for the SPT version.
    """
    root.mkdir(parents=True)
    game = GameFolder(root, layout)
    programs = spt_program_files(layout)
    if not readable_version:
        programs[f"{layout.runtime}/SPT.Server.exe"] = build_executable({})
    game.write(programs, executable=[f"{layout.runtime}/SPT.Server.Linux"])
    game.write(game_client_files(layout))
    game.write(player_files(layout))
    game.write_profile(profile_document("Nikita"))
    return game


def spt_program_files(layout: Layout) -> dict[str, bytes]:
    """Return what an SPT release of ``layout`` ships, keyed by game-relative path.

    Every file names the SPT version, so two releases differ in all of them.
    """
    runtime, version = layout.runtime, layout.spt_version
    static = f"{runtime}/SPT_Data"
    database = f"{static}/database"
    return {
        f"{runtime}/SPT.Server.exe": build_executable({"ProductName": "SPT.Server", "FileVersion": version}),
        f"{runtime}/SPT.Server.Linux": b"\x7fELF\x02\x01\x01\x00" + f"server {version}".encode(),
        f"{runtime}/SPT.Launcher.exe": build_executable({"ProductName": "SPT.Launcher", "FileVersion": version}),
        f"{runtime}/SPTarkov.Server.Core.dll": library(f"server core {version}"),
        f"{runtime}/sptLogger.json": _json({"release": version, "loggers": []}),
        f"{static}/configs/core.json": _json(
            {"projectName": "SPT", "compatibleTarkovVersion": f"0.16.9.{layout.client_build}", "release": version}
        ),
        f"{static}/configs/http.json": _json({"ip": "127.0.0.1", "port": 6969, "release": version}),
        f"{static}/images/launcher/bg.png": b"\x89PNG\r\n\x1a\n" + version.encode(),
        **{f"{database}/{path}": content for path, content in _vanilla_database(version).items()},
        "BepInEx/core/BepInEx.dll": library(f"BepInEx {version}"),
        "BepInEx/core/0Harmony.dll": library(f"Harmony {version}"),
        "BepInEx/plugins/spt/spt-core.dll": library(f"spt-core {version}"),
        "BepInEx/plugins/spt/spt-common.dll": library(f"spt-common {version}"),
        "BepInEx/patchers/spt-prepatch.dll": library(f"spt-prepatch {version}"),
        "winhttp.dll": library(f"doorstop {version}"),
        "doorstop_config.ini": f"[General]\r\nenabled=true\r\n; {version}\r\n".encode(),
        ".doorstop_version": f"4.4.0 {version}\n".encode(),
        "LICENSE-BepInEx.txt": f"LGPL 2.1, SPT {version}\n".encode(),
        **(_il2cpp_program_files(runtime, version) if layout.il2cpp else {}),
    }


def _il2cpp_program_files(runtime: str, version: str) -> dict[str, bytes]:
    """Return what a release of SPT 5 ships besides, for a client built with IL2CPP."""
    return {
        "version.dll": library(f"proxy {version}"),
        "dotnet/coreclr.dll": library(f"coreclr {version}"),
        "BepInEx/core/BepInEx.Unity.IL2CPP.dll": library(f"BepInEx for IL2CPP {version}"),
        "BepInEx/unity-libs/6000.5.7.zip": zip_archive({"UnityEngine.CoreModule.dll": library("unity")}),
        **patch_files(runtime, version),
    }


def release_archive(layout: Layout) -> bytes:
    """Return the published archive of the SPT release ``layout`` names."""
    return zip_archive(spt_program_files(layout))


def game_client_files(layout: Layout) -> dict[str, bytes]:
    """Return the files of the game itself, which sptmod must never touch."""
    client_version = f"0.16.9.5-{layout.client_build}.36018"
    code = ORIGINALS if layout.il2cpp else {"EscapeFromTarkov_Data/Managed/Assembly-CSharp.dll": library("assembly")}
    return {
        **code,
        "EscapeFromTarkov.exe": build_executable({"ProductVersion": client_version, "FileVersion": "2022.3.43.1"}),
        "UnityPlayer.dll": library("unity"),
        "ConsistencyInfo": b'{"Version":"' + client_version.encode() + b'"}',
        "BattlEye/BEClient_x64.dll": library("battleye"),
        "EscapeFromTarkov_Data/globalgamemanagers": b"\x00\x01managers",
        "EscapeFromTarkov_Data/StreamingAssets/Windows/assets.bundle": b"UnityFS\x00bundle",
    }


def player_files(layout: Layout) -> dict[str, bytes]:
    """Return what playing leaves behind: configs, logs, caches and backups."""
    user = f"{layout.runtime}/user"
    return {
        f"{CONFIG_ROOT}/BepInEx.cfg": b"[Caching]\r\nEnableAssemblyCache = true\r\n",
        f"{CONFIG_ROOT}/com.bepis.bepinex.configurationmanager.cfg": b"[General]\nShow config manager = F12\n",
        "BepInEx/LogOutput.log": b"[Message: BepInEx] Chainloader startup complete\r\n",
        "BepInEx/cache/chainloader_typeloader.dat": b"\x00\x07typeloader",
        "Logs/log_2025.06.01_12-00-00/application.log": b"2025-06-01 12:00:00|Info|application|start\r\n",
        f"{user}/logs/server-2025-06-01.log": b"server started\n",
        f"{user}/cache/bundleHashCache.json": b'{"bundles":{}}',
        f"{user}/certs/server.key": b"-----BEGIN KEY-----\nsynthetic\n-----END KEY-----\n",
        f"{user}/Launcher/LauncherSettings.json": b'{"Server":{"Url":"https://127.0.0.1:6969"}}',
        f"{user}/profiles/backups/2025-06-01/{DEFAULT_PROFILE_ID}.json": b'{"info":{"id":"old"}}',
    }


def profile_document(
    nickname: str,
    profile_id: str = DEFAULT_PROFILE_ID,
    *,
    extra_items: Iterable[str] = (),
    extra_traders: Iterable[str] = (),
    extra_quests: Iterable[str] = (),
) -> dict[str, object]:
    """Return a player profile using vanilla content plus the ``extra`` IDs.

    Args:
        nickname: The name of the character.
        profile_id: The ID of the profile, also its file name.
        extra_items: Templates of further stash items, one item each.
        extra_traders: IDs of further traders the player knows.
        extra_quests: IDs of further quests the player accepted.
    """
    stash_id = "68a1f0c2d4e5b6a7c8d90001"
    templates = [VANILLA_ROUBLES, VANILLA_RIFLE, *extra_items]
    items = [
        {"_id": stash_id, "_tpl": VANILLA_STASH_TEMPLATE},
        *(
            {"_id": f"68a1f0c2d4e5b6a7c8d9{index:04x}", "_tpl": template, "parentId": stash_id, "slotId": "hideout"}
            for index, template in enumerate(templates, start=0x100)
        ),
    ]
    character: dict[str, object] = {
        "_id": profile_id,
        "Info": {"Nickname": nickname, "Side": "Usec", "Level": 17, "Experience": 250000},
        "Inventory": {"items": items, "stash": stash_id, "equipment": stash_id},
        "Encyclopedia": dict.fromkeys(templates, True),
        "TradersInfo": {trader: {"standing": 0.35, "salesSum": 120} for trader in [VANILLA_TRADER, *extra_traders]},
        "Quests": [{"qid": quest, "status": 2} for quest in [VANILLA_QUEST, *extra_quests]],
    }
    return {
        "info": {"id": profile_id, "username": nickname.lower(), "edition": "Standard"},
        "characters": {"pmc": character, "scav": {}},
        "suits": [],
        "dialogues": {},
    }


def _vanilla_database(version: str) -> dict[str, bytes]:
    templates = [VANILLA_STASH_TEMPLATE, VANILLA_ROUBLES, VANILLA_RIFLE]
    return {
        "globals.json": _json({"config": {}, "release": version}),
        "templates/items.json": _json(
            {
                template: {"_id": template, "_name": f"item {index}", "_props": {"release": version}}
                for index, template in enumerate(templates)
            }
        ),
        "templates/quests.json": _json({VANILLA_QUEST: {"_id": VANILLA_QUEST, "QuestName": "Debut"}}),
        "templates/achievements.json": _json([{"id": VANILLA_ACHIEVEMENT, "rarity": "Common"}]),
        f"traders/{VANILLA_TRADER}/base.json": _json({"_id": VANILLA_TRADER, "nickname": "Prapor"}),
        "hideout/production.json": _json({"recipes": [{"_id": VANILLA_RECIPE, "endProduct": VANILLA_ROUBLES}]}),
        "locales/global/en.json": _json({f"{VANILLA_ROUBLES} Name": "Roubles ₽"}),
    }


def _json(document: object) -> bytes:
    return json.dumps(document, indent=2, ensure_ascii=False).encode()
