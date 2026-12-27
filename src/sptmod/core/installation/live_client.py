"""Finding and reading the player's own live Escape from Tarkov, which is never changed."""

import glob
import json
import os
import re
import sys
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Final

from sptmod.core.errors import LiveClientError
from sptmod.core.game_dir import BEPINEX_DIR, CLIENT_EXE_NAME, read_client_build, read_pe_file_version
from sptmod.core.installation.copying import CopyPlan, is_left_out, plan_copy
from sptmod.core.models import Json
from sptmod.core.whitelist import RUNTIME_DIR_NAMES

if sys.platform == "win32":
    import winreg

CONSISTENCY_FILE_NAME: Final = "ConsistencyInfo"

_STEAM_APP_ID: Final = "3932890"
# The Steam app keeps the game itself in this subfolder.
_STEAM_GAME_DIR: Final = "build"
_STEAM_KEY: Final = r"Software\Valve\Steam"
_LAUNCHER_KEY: Final = r"Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Uninstall\EscapeFromTarkov"
# The code of the game; without all of it the game does not start.
_CODE_PREFIX: Final = "escapefromtarkov_data/il2cpp_data/"
_REPAIR_ADVICE: Final = "Let the launcher of the game or Steam check the game files, then try again."
_MOST_NAMED: Final = 3
_MAX_CONSISTENCY_BYTES: Final = 32 * 1024 * 1024

_VERSION: Final = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,9})+")
_BUILD: Final = re.compile(r"[0-9]{1,9}")
_MD5: Final = re.compile(r"[0-9a-fA-F]{32}")
# Older library lists number the folders instead of naming them "path".
_LIBRARY_PATH: Final = re.compile(r'"(?:path|\d+)"\s+"((?:\\.|[^"\\])*)"')
_INSTALL_DIR: Final = re.compile(r'"installdir"\s+"((?:\\.|[^"\\])*)"')
# The launcher's section of a Wine registry file, up to the next section.
_WINE_LOCATION: Final = re.compile(
    rf'^\[{re.escape(_LAUNCHER_KEY.replace("\\", "\\\\"))}\](?:(?!^\[).)*?^"InstallLocation"="((?:\\.|[^"\\])*)"',
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)
_ESCAPE: Final = re.compile(r"\\(?:x([0-9a-fA-F]{1,4})|(.))")
_LUTRIS_PREFIX: Final = re.compile(r"^[ \t]+prefix:[ \t]+(\S.*?)[ \t]*$", re.MULTILINE)


@dataclass(frozen=True)
class LiveClient:
    """One live Escape from Tarkov: ``size`` is what a copy needs, ``origin`` says where it was found."""

    path: Path
    version: str
    build: int
    size: int
    origin: str


@dataclass(frozen=True)
class ConsistencyEntry:
    """One file the game ships.

    ``path`` is relative and uses ``/``. ``checksum`` is the sum of all bytes as
    a signed 32-bit integer; clients before 1.0 carry the hex ``md5`` instead.
    An entry may have neither (``None`` and ``""``). ``is_critical`` is the
    game's own mark for files it cannot do without.
    """

    path: str
    size: int
    checksum: int | None
    md5: str
    is_critical: bool = False


@dataclass(frozen=True)
class Consistency:
    """What the ``ConsistencyInfo`` of a live client says about it."""

    version: str
    build: int
    entries: tuple[ConsistencyEntry, ...]


def find_live_clients() -> list[LiveClient]:
    """Return every usable live client on this computer, Steam's first and each folder once.

    Places that are missing, unreadable or malformed are skipped, and so are
    games :func:`read_live_client` refuses.
    """
    found: list[LiveClient] = []
    seen: set[str] = set()
    for candidate, origin in _candidates():
        folder = _game_folder(candidate)
        if folder is None or os.path.realpath(folder) in seen:
            continue
        seen.add(os.path.realpath(folder))
        try:
            found.append(read_live_client(folder, origin))
        except LiveClientError:
            continue
    return found


def read_live_client(path: Path, origin: str = "chosen") -> LiveClient:
    """Read version, build and size of the live client in ``path``.

    The folder of the Steam app is accepted as well; the game lies in its
    subfolder ``build``.

    Raises:
        LiveClientError: ``path`` holds no live client that can be copied, or
            one that lacks a file it needs.
    """
    if not os.path.isdir(path):
        raise LiveClientError(f"{path} is not a folder.")
    folder = _game_folder(path)
    if folder is None:
        raise LiveClientError(f"{path} does not contain Escape from Tarkov ({CLIENT_EXE_NAME} is missing).")
    if any(os.path.isdir(folder / name) for name in (*RUNTIME_DIR_NAMES, BEPINEX_DIR)):
        raise LiveClientError(f"{folder} is an SPT installation, not the original Escape from Tarkov.")
    version, build = _read_version(folder)
    copy = plan_copy(folder)
    check_files(copy)
    return LiveClient(path=folder, version=version, build=build, size=copy.size, origin=origin)


def check_files(copy: CopyPlan, needed: Collection[str] = ()) -> list[str]:
    """Compare what ``copy`` takes from the game with the files the game lists, by name and size.

    Returns what the player should know: that files are missing the game can
    start without, or that there is no list to compare with. Files the game
    does not list are normal.

    Raises:
        LiveClientError: a file the game cannot do without is missing or has
            another size: one the game marks as critical, one directly in its
            folder, or a part of its code. So is one of ``needed``, which are
            paths with ``/`` in any casing.
    """
    consistency = read_consistency(copy.source)
    if consistency is None:
        return [
            "Whether your game is complete could not be checked, because it has no readable list of its files "
            f"({CONSISTENCY_FILE_NAME}). If the new installation does not start, let the launcher of the game "
            "or Steam check the game files."
        ]
    present = {(file.as_posix().casefold(), size) for file, size in zip(copy.files, copy.sizes, strict=True)}
    damaged = [
        entry
        for entry in consistency.entries
        if (entry.path.casefold(), entry.size) not in present and not is_left_out(entry.path)
    ]
    also_needed = {path.casefold() for path in needed}
    for entry in damaged:
        if is_needed(entry) or entry.path.casefold() in also_needed:
            raise LiveClientError(
                f"Escape from Tarkov in {copy.source} is damaged: {entry.path} is missing or incomplete. "
                f"{_REPAIR_ADVICE}"
            )
    if not damaged:
        return []
    names = ", ".join(entry.path for entry in damaged[:_MOST_NAMED])
    more = ", ..." if len(damaged) > _MOST_NAMED else ""
    count = "1 file of your game is" if len(damaged) == 1 else f"{len(damaged)} files of your game are"
    return [f"{count} missing or incomplete: {names}{more}. {_REPAIR_ADVICE}"]


def is_needed(entry: ConsistencyEntry) -> bool:
    """Return whether the game cannot do without the listed file.

    That is one it marks as critical, one directly in its folder, or a part of
    its code. Logs and backups never are.
    """
    if is_left_out(entry.path):
        return False
    return entry.is_critical or "/" not in entry.path or entry.path.casefold().startswith(_CODE_PREFIX)


def read_consistency(folder: Path) -> Consistency | None:
    """Return what the ``ConsistencyInfo`` in ``folder`` says, ``None`` without a usable one.

    Entries without a usable path or size are left out, and so is the one the
    file has for itself: real ones give it a wrong size.

    Raises:
        LiveClientError: The file cannot be read, is over 32 MiB, or names a
            path outside the folder.
    """
    source = folder / CONSISTENCY_FILE_NAME
    if not os.path.isfile(source):
        return None
    try:
        with source.open("rb") as stream:
            raw = stream.read(_MAX_CONSISTENCY_BYTES + 1)
    except OSError as exc:
        raise LiveClientError(f"{source} cannot be read: {exc}") from exc
    if len(raw) > _MAX_CONSISTENCY_BYTES:
        raise LiveClientError(f"{source} is too large to be the file of Escape from Tarkov.")
    try:
        data: Json = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    version, entries = data.get("Version"), data.get("Entries")
    if not isinstance(version, str) or not _VERSION.fullmatch(version) or not isinstance(entries, list):
        return None
    return Consistency(
        version=version,
        build=int(version.rpartition(".")[2]),
        entries=tuple(entry for item in entries if (entry := _consistency_entry(item)) is not None),
    )


def _consistency_entry(item: Json) -> ConsistencyEntry | None:
    """Return the entry ``item`` describes, ``None`` when path or size are unusable."""
    if not isinstance(item, dict):
        return None
    path, size = item.get("Path"), _whole_number(item.get("Size"))
    if not isinstance(path, str) or size is None or size < 0:
        return None
    relative = _safe_relative_path(path)
    if not relative or relative.casefold() == CONSISTENCY_FILE_NAME.casefold():
        return None
    md5 = item.get("Hash")
    return ConsistencyEntry(
        path=relative,
        size=size,
        checksum=_whole_number(item.get("Checksum")),
        md5=md5.lower() if isinstance(md5, str) and _MD5.fullmatch(md5) else "",
        is_critical=item.get("IsCritical") is True,
    )


def _whole_number(value: Json) -> int | None:
    """Return ``value`` when it is an integer; ``True`` and ``False`` are none."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _safe_relative_path(path: str) -> str:
    """Return ``path`` with ``/`` between its parts, refusing one that leaves the game folder."""
    unified = path.replace("\\", "/")
    parts = [part for part in unified.split("/") if part not in ("", ".")]
    # Windows drops spaces and dots at the end of a name, so ".. " is ".." too.
    climbs = any(not part.strip(" .") for part in parts)
    if climbs or unified.startswith("/") or ":" in path or "\0" in path:
        raise LiveClientError(f"{CONSISTENCY_FILE_NAME} names a file outside the game folder: {path!r}")
    return "/".join(parts)


def _read_version(folder: Path) -> tuple[str, int]:
    """Return version and build of the game in ``folder``, which exe and ``ConsistencyInfo`` have to agree on."""
    exe = folder / CLIENT_EXE_NAME
    exe_build = read_client_build(exe)
    consistency = read_consistency(folder)
    if not _BUILD.fullmatch(exe_build):
        if consistency is None:
            raise LiveClientError(f"The version of Escape from Tarkov in {folder} cannot be determined.")
        return consistency.version, consistency.build
    if consistency is None:
        return _exe_version(exe, exe_build), int(exe_build)
    if consistency.build != int(exe_build):
        raise LiveClientError(
            f"Escape from Tarkov in {folder} is in the middle of an update. Finish the update, then try again."
        )
    return consistency.version, consistency.build


def _exe_version(exe: Path, build: str) -> str:
    """Return the version up to ``build`` as ``ConsistencyInfo`` writes it, only ``build`` when the exe has no such."""
    components = (read_pe_file_version(exe) or "").replace("-", ".").split(".")
    return ".".join(components[:-1]) if components[-2:-1] == [build] else build


def _game_folder(path: Path) -> Path | None:
    """Return ``path`` or its subfolder ``build``, whichever holds the game."""
    for folder in (path, path / _STEAM_GAME_DIR):
        if os.path.isfile(folder / CLIENT_EXE_NAME):
            return folder
    return None


def _candidates() -> Iterator[tuple[Path, str]]:
    """Yield every folder that may hold the game, with where it was found, in the order of preference."""
    libraries = _distinct(_steam_libraries())
    for library in libraries:
        manifest = _read_text(library / f"steamapps/appmanifest_{_STEAM_APP_ID}.acf")
        for name in _INSTALL_DIR.findall(manifest):
            yield library / "steamapps/common" / _unescape(name) / _STEAM_GAME_DIR, "Steam"
    installed = Path(_windows_registry_text(_LAUNCHER_KEY, "InstallLocation"))
    yield from ((folder, "Battlestate launcher") for folder in _distinct([installed]))
    for prefix in _distinct(_wine_prefixes(libraries)):
        for written in _WINE_LOCATION.findall(_read_text(prefix / "system.reg")):
            windows_path = PureWindowsPath(_unescape(written))
            drive = prefix / "dosdevices" / windows_path.drive.lower()
            if re.fullmatch("[a-z]:", drive.name) and os.path.isdir(drive):
                yield Path(os.path.realpath(drive), *windows_path.parts[1:]), "Wine"


def _steam_libraries() -> Iterator[Path]:
    """Yield the folder of every Steam installation and the libraries each of them lists."""
    home = Path.home()
    for steam in (
        Path(_windows_registry_text(_STEAM_KEY, "SteamPath")),
        _xdg_folder("XDG_DATA_HOME", ".local/share") / "Steam",
        home / ".steam/steam",
        home / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
        home / "snap/steam/common/.local/share/Steam",
    ):
        yield steam
        for path in _LIBRARY_PATH.findall(_read_text(steam / "steamapps/libraryfolders.vdf")):
            yield Path(_unescape(path))


def _wine_prefixes(libraries: Iterable[Path]) -> Iterator[Path]:
    """Yield every folder that may be a Wine prefix, the player's own choice first."""
    home = Path.home()
    yield Path(os.environ.get("WINEPREFIX", ""))
    yield home / ".wine"
    for library in libraries:
        yield from _matches(library / "steamapps/compatdata", "*/pfx")
    # The default prefix of umu is umu-default in the same folder.
    yield from _matches(home / "Games/umu", "*")
    flatpak = home / ".var/app/net.lutris.Lutris"
    for settings in (
        _xdg_folder("XDG_CONFIG_HOME", ".config"),
        _xdg_folder("XDG_DATA_HOME", ".local/share"),
        flatpak / "config",
        flatpak / "data",
    ):
        for game in _matches(settings / "lutris/games", "*.yml"):
            for written in _LUTRIS_PREFIX.findall(_read_text(game)):
                yield Path(os.path.expanduser(_yaml_text(written)))


def _yaml_text(written: str) -> str:
    """Return the text of the one-line YAML value ``written``, ``""`` when it is malformed."""
    if written.startswith("'"):
        return written[1:-1].replace("''", "'")
    if not written.startswith('"'):
        return written
    try:
        # JSON knows the same escapes but for \xHH.
        return str(json.loads(written.replace("\\x", "\\u00")))
    except ValueError:
        return ""


def _unescape(text: str) -> str:
    r"""Resolve ``\\``, ``\"`` and Wine's ``\x4e00`` in a quoted text of Steam or Wine."""
    return _ESCAPE.sub(lambda match: chr(int(match[1], 16)) if match[1] else match[2], text)


def _xdg_folder(variable: str, default: str) -> Path:
    """Return the folder ``variable`` names, otherwise ``default`` in the home folder."""
    return Path(os.environ.get(variable) or Path.home() / default)


def _distinct(paths: Iterable[Path]) -> list[Path]:
    """Return the existing folders with an absolute path among ``paths``, each real one once."""
    folders: dict[str, Path] = {}
    for path in paths:
        if path.is_absolute() and os.path.isdir(path):
            folders.setdefault(os.path.realpath(path), path)
    return list(folders.values())


def _matches(folder: Path, pattern: str) -> list[Path]:
    """Return what matches ``pattern`` in ``folder`` by name, nothing when it cannot be read."""
    return [folder / name for name in sorted(glob.glob(pattern, root_dir=folder))]


def _read_text(path: Path) -> str:
    """Return the text of ``path``, empty when it cannot be read."""
    try:
        return path.read_text(encoding="utf-8", errors="replace") if os.path.isfile(path) else ""
    except OSError:
        return ""


def _windows_registry_text(key: str, name: str) -> str:
    """Return the text ``name`` of the registry ``key`` on Windows, empty without one."""
    if sys.platform == "win32":
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, key) as handle:
                    return str(winreg.QueryValueEx(handle, name)[0])
            except OSError:
                continue
    return ""
