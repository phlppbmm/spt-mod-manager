"""A mod with files the player and the game put next to it, and how to tell that none got lost.

A plain import module, not a pytest plugin. ``CoolMod`` lives in two folders,
one per half of the game. ``write_players_files`` adds what nobody ever
recorded: presets, a cache, a script and links, with the names and the content
that break careless copying. ``assert_nothing_blocks`` does what a player does
next, because files left in a folder no mod uses stop every later operation.
"""

from pathlib import Path

from game_sequences import MODS, PLUGINS, Files, mod_archive, package_json, write_files
from sptmod.core import services
from sptmod.core.game_dir import detect_layout

SERVER = f"{MODS}/CoolMod"
CLIENT = f"{PLUGINS}/CoolMod"
PRESET = f"{SERVER}/Presets/my preset.json"
CLIENT_PRESET = f"{CLIENT}/presets/mine.json"
PLAYERS_FILES: Files = {
    PRESET: "hours of work\r\n",
    f"{SERVER}/Presets/Größe – 測試.json": "ünïcode",
    f"{SERVER}/cache/state.bin": bytes(range(256)) + b"\r\n\x00\n",
    CLIENT_PRESET: "hours of work on the other half",
    f"{CLIENT}/empty.txt": b"",
}
SCRIPT = f"{SERVER}/tools/run.sh"
LINKS = {f"{SERVER}/Presets/current.json": "my preset.json", f"{CLIENT}/nowhere": "../gone/for good.txt"}


def release(version: str = "1.0.0") -> Files:
    """Return the files one release of CoolMod ships besides its ``package.json``."""
    return {f"{SERVER}/mod.js": f"code of {version}", f"{CLIENT}/cool.dll": f"MZ {version}"}


def whole_release(version: str = "1.0.0") -> Files:
    """Return every file one release of CoolMod ships."""
    return {f"{SERVER}/package.json": package_json("CoolMod", version), **release(version)}


def in_layout(root: Path, path: str) -> str:
    """Return ``path``, written for the ``SPT`` layout, as it is in the layout of ``root``."""
    return path.replace(MODS, detect_layout(root).mods_dir.as_posix(), 1)


def write_players_files(root: Path) -> list[Path]:
    """Put all the files nobody recorded into the folders of CoolMod and return their paths, sorted."""
    write_files(root, {in_layout(root, path): content for path, content in PLAYERS_FILES.items()})
    script = root / in_layout(root, SCRIPT)
    write_files(root, {in_layout(root, SCRIPT): "#!/bin/sh\n"})
    script.chmod(0o755)
    for link, target in LINKS.items():
        (root / in_layout(root, link)).symlink_to(target)
    return sorted(Path(in_layout(root, path)) for path in (*PLAYERS_FILES, SCRIPT, *LINKS))


def install_files(root: Path, name: str, files: Files, version: str = "1.0.0") -> None:
    """Install a release of ``name`` from an archive written next to the game folder."""
    services.install_from_archive(root, mod_archive(root.parent / "archives", name, version, files))


def texts_in(root: Path, folder: str) -> dict[str, str]:
    """Return the content of every file directly in ``folder`` by its name."""
    return {file.name: file.read_text("utf-8") for file in (root / folder).iterdir() if file.is_file()}


def cool_folders(root: Path) -> list[str]:
    """Return which of the two folders of CoolMod are there for the game to load."""
    return [folder for folder in (SERVER, CLIENT) if (root / in_layout(root, folder)).exists()]


def steps_taken(root: Path) -> list[str]:
    """Identify every recorded step of the folder, newest first."""
    return [commit.hash for commit in services.history(root)]


def assert_nothing_blocks(root: Path) -> None:
    """Turn the unrelated mod Neighbour off and on, and expect no file in anybody's way."""
    services.disable_mod(root, "Neighbour")
    services.enable_mod(root, "Neighbour")
    report = services.status(root)
    assert not report.manual_mods
    assert not report.other_untracked
    assert not report.other_modified
