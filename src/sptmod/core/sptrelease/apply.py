"""Path logic shared by applying and undoing an SPT release.

Which files of an unpacked release belong in the game directory, which files
of the installed program set the release no longer provides, which client
build it asks for, and how two SPT versions compare.
"""

import json
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from sptmod.core.errors import ArchiveError
from sptmod.core.game_dir import (
    BEPINEX_CORE_DIR,
    DOTNET_DIR,
    IL2CPP_PROXY_FILE,
    SPT5_PLUGIN_DIR,
    SPT5_PREPATCH_FILE,
    SPT_DATA_DIR_NAME,
    SPT_OWN_CLIENT_PATHS,
    UNITY_LIBS_DIR,
    GameLayout,
    is_game_program_path,
    is_il2cpp_program_file,
    is_spt_own_path,
)
from sptmod.core.models import Json
from sptmod.core.sptrelease.client import SptRelease
from sptmod.core.whitelist import IL2CPP_CORE_FILE, RUNTIME_DIR_NAMES

CLIENT_BUILD_FIELD: Final = "compatibleTarkovVersion"

# Directory names the whitelist keeps out of the repository wherever they
# appear: the caches and logs the server writes while it runs.
RUNTIME_DIR_EXCLUDES: Final[frozenset[str]] = frozenset({"cache", "logs"})

_VERSION_COMPONENTS: Final = 3


@dataclass(frozen=True)
class ReleaseFile:
    """One file of an unpacked release with its place in the game directory.

    Attributes:
        source: The file inside the unpacked release.
        target: Where it belongs, relative to the game directory.
    """

    source: Path
    target: Path


def version_key(version: str) -> tuple[int, int, int]:
    """Return the three numeric components of ``version``, padded with zeros.

    A missing or non-numeric component counts as zero, so an unknown version
    sorts before every published one.
    """
    chunks = version.strip().removeprefix("v").split(".")[:_VERSION_COMPONENTS]
    parts = [int(chunk) if chunk.isdigit() else 0 for chunk in chunks]
    filled = [*parts, 0, 0, 0]
    return filled[0], filled[1], filled[2]


def compare_versions(left: str, right: str) -> int:
    """Return -1, 0 or 1 as ``left`` sorts before, with or after ``right``.

    The first three dot-separated components are compared as numbers, as
    :func:`version_key` reads them.
    """
    first, second = version_key(left), version_key(right)
    if first == second:
        return 0
    return -1 if first < second else 1


def same_version_line(left: str, right: str) -> bool:
    """Return whether both versions share their major and minor component."""
    return version_key(left)[:2] == version_key(right)[:2]


def new_installation_reason(version: str, current: str) -> str:
    """Return why SPT ``version`` cannot replace the installed ``current``, or ``""``.

    Another major version needs another game client and other mods, so it is
    never put over an existing installation. A version without a readable major
    component cannot be judged and has no reason.
    """
    majors = {version_key(version)[0], version_key(current)[0]}
    if len(majors) == 1 or 0 in majors:
        return ""
    return (
        f"SPT {version} needs a new installation. sptmod cannot change your SPT {current} "
        f"to it, and mods made for SPT {current} do not work there."
    )


def release_files(unpacked: Path, layout: GameLayout) -> list[ReleaseFile]:
    """Return the files of the release below ``unpacked`` that ``layout`` takes.

    Only files of the SPT program set are taken; player content, mod settings
    and anything else a release may ship are left where they are. That goes for
    the settings in ``BepInEx/config`` too: an update never writes them, so a new
    installation has to take them from the release on its own. Releases
    name the runtime directory ``SPT_Runtime``, which is rewritten to the
    runtime directory the installation actually uses.

    Raises:
        ArchiveError: the release holds more than one runtime directory.
    """
    files: list[ReleaseFile] = []
    for source in sorted(_tree(unpacked)):
        target = _to_layout(source.relative_to(unpacked), layout)
        if is_game_program_path(target, layout) and not _is_excluded(target):
            files.append(ReleaseFile(source=source, target=target))
    tops = {file.source.relative_to(unpacked).parts[0] for file in files}
    if len(tops.intersection(RUNTIME_DIR_NAMES)) > 1:
        raise ArchiveError(
            f"The downloaded SPT release holds more than one SPT folder "
            f"({' and '.join(RUNTIME_DIR_NAMES)}), so it is unclear which one is "
            f"meant. Nothing was changed."
        )
    return files


def is_of_other_generation(files: Collection[Path], layout: GameLayout) -> bool:
    """Return whether ``files`` are an SPT 5 for a folder of SPT 4, or the reverse.

    The names decide, relative to the game directory or to an unpacked release.
    A single file only SPT 5 has makes it one, so an incomplete SPT 5 counts
    too. Files that tell nothing belong to no other generation.
    """
    if any(is_il2cpp_program_file(file) for file in files):
        return not layout.is_il2cpp
    return layout.is_il2cpp and any(is_spt_own_path(file) for file in files)


def release_is_of_other_generation(unpacked: Path, layout: GameLayout) -> bool:
    """Return whether the release below ``unpacked`` needs the game of another SPT than ``layout`` has."""
    return is_of_other_generation([file.relative_to(unpacked) for file in _tree(unpacked)], layout)


def essential_files(layout: GameLayout) -> tuple[Path, ...]:
    """Return the single files an SPT does not run without.

    SPT 4 has not shipped all of them in every version; SPT 5 always has.
    """
    il2cpp = (
        IL2CPP_PROXY_FILE,
        DOTNET_DIR / "coreclr.dll",
        DOTNET_DIR / "System.Private.CoreLib.dll",
        IL2CPP_CORE_FILE,
        SPT5_PLUGIN_DIR / "SPTushonka.Core.dll",
        SPT5_PREPATCH_FILE,
    )
    return (
        layout.runtime_dir / "SPT.Server.dll",
        layout.runtime_dir / "SPTarkov.Server.Core.dll",
        layout.spt_data_dir / "database" / "templates" / "items.json",
        Path("winhttp.dll"),
        Path("doorstop_config.ini"),
        *(il2cpp if layout.is_il2cpp else ()),
    )


def missing_parts(files: Collection[Path], layout: GameLayout) -> list[str]:
    """Name what ``files`` lacks to be a whole SPT for the folder of ``layout``.

    That is a server executable, SPT's data, the BepInEx runtime and every
    essential file the game directory has now. A folder of SPT 5 needs all of
    them and the zip of Unity libraries, also when it lacks them now: antivirus
    programs delete some, and applying the release again has to bring them back.
    """
    parts = {
        f"the server program {layout.server_exe.name}": any(
            program in files for program in layout.server_programs
        ),
        f"the folder {layout.spt_data_dir.name}": any(
            file.is_relative_to(layout.spt_data_dir) for file in files
        ),
        f"the folder {BEPINEX_CORE_DIR.as_posix()}": any(
            file.is_relative_to(BEPINEX_CORE_DIR) for file in files
        ),
        **{
            file.as_posix(): file in files
            for file in essential_files(layout)
            if layout.is_il2cpp or (layout.root / file).is_file()
        },
    }
    if layout.is_il2cpp:
        parts[f"the zip file in {UNITY_LIBS_DIR.as_posix()}"] = any(
            file.parent == UNITY_LIBS_DIR and file.suffix == ".zip" for file in files
        )
    return [name for name, present in parts.items() if not present]


def missing_from_release(files: Sequence[ReleaseFile], layout: GameLayout) -> list[str]:
    """Name what the release ``files`` lack to replace the SPT of ``layout``.

    Beyond :func:`missing_parts` a release needs every server executable the
    game directory has now, and an empty file counts as missing.
    """
    shipped = {file.target for file in files}
    filled = {file.target for file in files if file.source.stat().st_size}
    named = [
        *missing_parts(filled, layout),
        *(
            file.as_posix()
            for file in (*layout.server_programs, *essential_files(layout))
            if file in shipped - filled
        ),
        *(
            program.as_posix()
            for program in layout.server_programs
            if program not in shipped and (layout.root / program).is_file()
        ),
    ]
    return list(dict.fromkeys(named))


def installed_program_files(layout: GameLayout) -> list[Path]:
    """Return the SPT program files present in ``layout``, relative to its root.

    That is the set a release replaces: what is in it but not in the release
    is what the release dropped.
    """
    root = layout.root
    found = {
        entry.relative_to(root)
        for entry in (
            *_children(root),
            *_children(root / layout.runtime_dir),
            *_tree(root / layout.spt_data_dir),
            *_tree(root / BEPINEX_CORE_DIR),
            *(_tree(root / DOTNET_DIR) if layout.is_il2cpp else ()),
            *_children(root / UNITY_LIBS_DIR),
            *[entry for own in SPT_OWN_CLIENT_PATHS for entry in _tree(root / own)],
        )
    }
    return sorted(
        entry
        for entry in found
        if is_game_program_path(entry, layout) and not _is_excluded(entry)
    )


def required_client_build(release: SptRelease, unpacked: Path) -> str:
    """Return the Escape from Tarkov build ``release`` needs, empty when unknown.

    The release names its build itself; when it does not, the trailing
    component of ``compatibleTarkovVersion`` in the core configuration of the
    unpacked release answers the same question.
    """
    if release.client_build:
        return release.client_build
    return _core_config_build(unpacked)


def _to_layout(member: Path, layout: GameLayout) -> Path:
    """Rewrite the runtime directory of an archive member to the one in use."""
    if member.parts[0] in RUNTIME_DIR_NAMES:
        return layout.runtime_dir.joinpath(*member.parts[1:])
    return member


def _is_excluded(entry: Path) -> bool:
    """Return whether ``entry`` lies in a cache or log directory."""
    return bool(RUNTIME_DIR_EXCLUDES.intersection(entry.parts[:-1]))


def _children(directory: Path) -> Iterator[Path]:
    """Yield the files directly inside ``directory``."""
    if not directory.is_dir():
        return
    yield from (entry for entry in directory.iterdir() if entry.is_file())


def _tree(directory: Path) -> Iterator[Path]:
    """Yield every file below ``directory``, or ``directory`` itself if it is one."""
    if directory.is_file():
        yield directory
        return
    yield from (entry for entry in directory.rglob("*") if entry.is_file())


def _core_config_build(unpacked: Path) -> str:
    """Return the client build the core configuration of the release names."""
    for name in RUNTIME_DIR_NAMES:
        config = unpacked / name / SPT_DATA_DIR_NAME / "configs" / "core.json"
        compatible = _compatible_version(config)
        build = compatible.rsplit(".", maxsplit=1)[-1]
        if build.isdigit():
            return build
    return ""


def _compatible_version(config: Path) -> str:
    """Return ``compatibleTarkovVersion`` of ``config``, empty when unreadable."""
    try:
        raw = config.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    try:
        content: Json = json.loads(raw)
    except json.JSONDecodeError:
        return ""
    if not isinstance(content, dict):
        return ""
    value = content.get(CLIENT_BUILD_FIELD)
    return value if isinstance(value, str) else ""
