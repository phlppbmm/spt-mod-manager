"""What a new installation takes over from the settings of an old one.

The old installation is only read. The settings of its mods are listed for the
player to redo; the settings of the official SPT launcher are carried over
without anything that points into the old folder.
"""

import json
import os
import re
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Final

from sptmod.core.assembly import read_assembly
from sptmod.core.errors import ModFileWriteError
from sptmod.core.game_dir import BEPINEX_CONFIG_DIR, detect_layout
from sptmod.core.launch.spawn import tokenize_launch_settings
from sptmod.core.models import ACTIVE_STATES, Json
from sptmod.core.ownership import present_ledger
from sptmod.core.records import TreeEntry
from sptmod.core.repo import Repo
from sptmod.core.services.common import mods_in
from sptmod.core.services.update_files import is_edited, may_hold_settings

# The settings of BepInEx itself and of the settings menu that comes with it.
_BEPINEX_OWN_CONFIGS: Final[frozenset[str]] = frozenset(
    {"bepinex.cfg", "com.bepis.bepinex.configurationmanager.cfg"}
)
_DEFAULT_VALUE: Final = "# Default value:"

_SEPARATORS: Final = re.compile(r"[\\/]+")
_BETWEEN_PATHS: Final = re.compile(r"[\s\"'=:;,]+")
SETTINGS_STAY: Final = "The new installation already has settings of the SPT launcher. They stay as they are."
_LINUX_SETTINGS: Final = "LinuxSettings"
_PREFIX_PATH: Final = "PrefixPath"
_DRIVE_C: Final = "drive_c"
_PREFIX_VARIABLE: Final = "WINEPREFIX="


def changed_settings(path: Path) -> dict[str, list[Path]]:
    """Return the settings files the player changed, relative to ``path``, per active mod.

    A file a mod shipped is compared with what it shipped, one its client
    plugin generated with the defaults written into it. Files that cannot be
    read are left out, and so are mods without a changed file.

    Raises:
        NotAGameDirError: ``path`` is no SPT installation.
        GitError: the history cannot be read.
    """
    layout = detect_layout(path)
    repo = Repo(path)
    commits = repo.log()
    active = {mod.name for mod in mods_in(commits) if mod.state in ACTIVE_STATES}
    if not active:
        return {}
    ledger = present_ledger(repo, layout, commits)
    owned = {file: layers[-1] for file, layers in ledger.layers.items() if layers[-1].owner in active}
    shipped = [file for file in owned if may_hold_settings(file) and _can_be_read(path / file)]
    blobs = repo.hash_files([path.absolute() / file for file in shipped], store=False)
    changed = {
        file: owned[file].owner
        for file, blob in zip(shipped, blobs, strict=True)
        if is_edited(file, replace(owned[file], entry=TreeEntry(owned[file].entry.mode, blob)), layout)
    }
    generated_by = {
        f"{plugin.guid}.cfg".casefold(): layer.owner
        for file, layer in owned.items()
        if file.suffix.lower() == ".dll"
        for plugin in read_assembly(path / file).plugins
    }
    for file in (path / BEPINEX_CONFIG_DIR).glob("*"):
        mod = generated_by.get(file.name.casefold())
        place = BEPINEX_CONFIG_DIR / file.name
        if mod and not ledger.owner(place) and _can_be_read(file) and _differs_from_defaults(file):
            changed[place] = mod

    result: dict[str, list[Path]] = {}
    for file, mod in sorted(changed.items()):
        if file.parent != BEPINEX_CONFIG_DIR or file.name.casefold() not in _BEPINEX_OWN_CONFIGS:
            result.setdefault(mod, []).append(file)
    return result


def _can_be_read(file: Path) -> bool:
    """Return whether ``file`` is a file, or a link to one, that can be opened."""
    return os.path.isfile(file) and os.access(file, os.R_OK)


def _differs_from_defaults(config: Path) -> bool:
    """Return whether an entry of a BepInEx ``config`` is not the default in the comment above it.

    An entry without that comment is one the plugin does not know any more.
    When no entry has one, a change cannot be excluded.
    """
    default: str | None = None
    has_defaults = has_entries = False
    for line in config.read_text(encoding="utf-8-sig", errors="replace").split("\n"):
        if line.startswith(_DEFAULT_VALUE):
            default = line.removeprefix(_DEFAULT_VALUE).strip()
            has_defaults = True
        elif "=" in line and not line.startswith("#"):
            has_entries = True
            if default is not None and line.partition("=")[2].strip() != default:
                return True
            default = None
    return has_entries and not has_defaults


def carry_launcher_settings(source: Path, target: Path, *, share_prefix: bool = False) -> list[str]:
    """Write the launcher settings of ``source`` into ``target`` and return what the player should know.

    Settings ``target`` has already stay as they are. The game folder becomes
    ``target``, every other text naming ``source`` is left out, and on Linux
    ``target`` gets a prefix of its own unless ``share_prefix`` is on. The
    settings may hold secrets, so no sentence and no error contains a value.

    Raises:
        NotAGameDirError: ``source`` or ``target`` is no SPT installation.
        ModFileWriteError: the settings cannot be written.
    """
    source, target = Path(os.path.abspath(source)), Path(os.path.abspath(target))
    place = target / detect_layout(target).launcher_settings_file
    if os.path.lexists(place):
        return [SETTINGS_STAY]
    try:
        text = (source / detect_layout(source).launcher_settings_file).read_text(encoding="utf-8-sig")
        old: Json = json.loads(text)
    except (OSError, ValueError):
        old = None
    if not isinstance(old, dict):
        return [
            "The old installation has no settings of the SPT launcher that can be read, so none were carried over. "
            "Start the SPT launcher of the new installation once to set it up."
        ]
    old.pop("GamePath", None)
    linux = old.get(_LINUX_SETTINGS) if sys.platform == "linux" else None
    old_prefix = _prefix_in_use(linux) if isinstance(linux, dict) else ""
    shared = old_prefix if share_prefix else ""
    names_source = _naming(source)
    # No text holds the zero byte, so nothing is taken out when no prefix is shared.
    notes = _drop_naming(old, "the old folder", lambda text: names_source(text.replace(shared or "\0", "")))
    if isinstance(linux, dict):
        linux.pop(_PREFIX_PATH, None)
        if not shared:
            notes += _drop_naming(old, "the prefix of the old installation", _setting_prefix(old_prefix))
    old.update({"GamePath": str(target), "EnableGamePath": False})
    if isinstance(linux, dict):
        if shared:
            linux[_PREFIX_PATH] = shared
            advice = " It lies inside the old folder, so keep the old folder." if names_source(shared) else ""
            notes.insert(0, f"Both installations use the same prefix, the one of the old installation.{advice}")
        else:
            prefix, note = _prefix_for(source, target, old_prefix)
            linux[_PREFIX_PATH] = str(prefix)
            notes.insert(0, f"The old installation has no prefix to share. {note}" if share_prefix else note)
    _write(place, old)
    return notes


def _prefix_in_use(linux: Mapping[str, Json]) -> str:
    """Return the prefix a start with the settings ``linux`` uses, empty when they name none.

    What the texts with environment variables assign wins over the setting.
    """
    prefix, default, launch = (
        text if isinstance(text := linux.get(name), str) else ""
        for name in (_PREFIX_PATH, "DefaultEnv", "LaunchSettings")
    )
    for token in (*tokenize_launch_settings(default), *tokenize_launch_settings(launch)):
        if token.startswith(_PREFIX_VARIABLE):
            prefix = token.removeprefix(_PREFIX_VARIABLE)
    return prefix


def _setting_prefix(old_prefix: str) -> Callable[[str], bool]:
    """Return the check whether a text would bring ``old_prefix``, or any other prefix, into a start."""
    names_prefix = _naming(Path(old_prefix)) if os.path.isabs(old_prefix) and _real(old_prefix) else None
    return lambda text: _PREFIX_VARIABLE in text or (names_prefix is not None and names_prefix(text))


def _drop_naming(settings: Json, what: str, is_unwanted: Callable[[str], bool]) -> list[str]:
    """Delete the unwanted texts from ``settings`` and return a sentence for each setting that named ``what``."""
    return [
        f"The launcher setting {name} named {what} and was not carried over. "
        f"Set it again in the SPT launcher if you need it."
        for name in dict.fromkeys(_drop(settings, is_unwanted))
    ]


def _naming(folder: Path) -> Callable[[str], bool]:
    """Return the check whether a text names ``folder`` or something in it, however it is spelled."""
    folders = {Path(_spelled(str(folder))), Path(_spelled(_real(str(folder))))}
    spellings: list[str] = []
    for known in folders:
        name = re.escape(known.as_posix())
        spellings += [name, f"(?i:[a-z]:{name})"]
        spellings += [
            f"(?i:c:/{re.escape(known.relative_to(parent).as_posix())})"
            for parent in known.parents
            if parent.name == _DRIVE_C
        ]
    # A name that goes on before or behind it is the one of another folder.
    named = re.compile(rf"(?<![\w.~/-])(?:{'|'.join(spellings)})(?![\w.()\[\]@+~#-])")

    def is_inside(path: str) -> bool:
        return os.path.isabs(path) and any(
            Path(place).is_relative_to(known) for place in (os.path.normpath(path), _real(path)) for known in folders
        )

    def names(text: str) -> bool:
        spelled = _spelled(text)
        if os.path.isabs(spelled) and os.path.lexists(spelled):
            # Text behind a space can be another word or belong to the name; here it is the name.
            return is_inside(spelled)
        return bool(named.search(spelled)) or any(map(is_inside, (spelled, *_BETWEEN_PATHS.split(spelled))))

    return names


def _spelled(text: str) -> str:
    """Return ``text`` with every separator, also a doubled or a Windows one, as a single slash."""
    return _SEPARATORS.sub("/", os.path.normcase(text))


def _real(path: str) -> str:
    """Return ``path`` with every link resolved, empty when there can be no such path."""
    try:
        return os.path.realpath(path)
    except ValueError:
        return ""


def _drop(value: Json, is_unwanted: Callable[[str], bool], place: str = "") -> list[str]:
    """Delete the unwanted texts from ``value``, however deep, and return the settings they were in."""
    dropped: list[str] = []
    if isinstance(value, dict):
        for key, item in list(value.items()):
            inner = f"{place}.{key}" if place else key
            if is_unwanted(key) or (isinstance(item, str) and is_unwanted(item)):
                del value[key]
                # The name itself can be the text that must not be shown.
                dropped.append(place if is_unwanted(key) else inner)
            else:
                dropped += _drop(item, is_unwanted, inner)
    elif isinstance(value, list):
        kept = [item for item in value if not (isinstance(item, str) and is_unwanted(item))]
        dropped += [place] * (len(value) - len(kept))
        value[:] = kept
        for item in kept:
            dropped += _drop(item, is_unwanted, place)
    return dropped


def _prefix_for(source: Path, target: Path, old_prefix: str) -> tuple[Path, str]:
    """Return the prefix ``target`` gets, which is not created here, and the sentence about it."""
    drive = next((folder for folder in (*target.parents, *target.resolve().parents) if folder.name == _DRIVE_C), None)
    if drive is not None:
        note = f"The new installation lies inside the prefix {drive.parent} and uses it."
        # Proton keeps the prefix itself in a folder of the one that is set.
        known = {_real(old_prefix), _real(f"{old_prefix}/pfx")} if old_prefix else set[str]()
        if _real(str(drive.parent)) in known or source.resolve().is_relative_to(drive.resolve()):
            note += " That is also the prefix of the old installation."
        return drive.parent, note
    prefix = target.with_name(f"{target.name}-prefix")
    number = 1
    while os.path.lexists(prefix):
        number += 1
        prefix = target.with_name(f"{target.name}-prefix-{number}")
    return prefix, f"The new installation gets a prefix of its own, {prefix}. The first start of the game creates it."


def _write(place: Path, settings: Json) -> None:
    """Write ``settings`` to ``place`` in one step.

    Raises:
        ModFileWriteError: it cannot be written; there is nothing at ``place`` then.
    """
    try:
        place.parent.mkdir(parents=True, exist_ok=True)
        descriptor, draft = tempfile.mkstemp(dir=place.parent, prefix=f".{place.name}-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as file:
                json.dump(settings, file, indent=2)
            os.replace(draft, place)
        except BaseException:
            os.unlink(draft)
            raise
    except OSError as error:
        raise ModFileWriteError(
            f"The settings of the SPT launcher cannot be written into the new installation: {error.strerror}. "
            f"Make sure the folder can be written to and the disk has space left, then try again."
        ) from error
