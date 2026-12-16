"""What a mod that is already in the game directory is adopted as, or why not."""

import os
from collections.abc import Iterator, Sequence
from dataclasses import replace
from itertools import chain, count
from pathlib import Path
from typing import Final

from sptmod.core.archive import CLIENT_PATCHERS_TARGET
from sptmod.core.assembly import read_assembly
from sptmod.core.change import Step
from sptmod.core.errors import ConflictError, ModNotFoundError, NotAGameDirError
from sptmod.core.game_dir import PLUGINS_DIR, GameLayout, is_spt_own_path, read_pe_file_version
from sptmod.core.models import ModInfo, ModState, ModType
from sptmod.core.modmeta import DLL_SUFFIX, ModMeta, build_trailers, read_package_leniently
from sptmod.core.records import Tree, is_readable, is_recordable, shown_name
from sptmod.core.services.common import UNSET_DATE, mod_entry_of
from sptmod.core.services.install_archive import preferred_dll, reject_multiline_metadata

_UNKNOWN_VERSION: Final = "0.0.0"


def adoption_target(path: Path, layout: GameLayout, target: Path) -> Path:
    """Return ``target`` relative to the game directory ``path``.

    Raises:
        NotAGameDirError: ``target`` lies outside ``path`` or below none of the
            mod paths.
        ModNotFoundError: ``target`` does not exist.
        ConflictError: ``target`` is part of SPT itself.
    """
    absolute = Path(os.path.abspath(path / target))
    # A link is the target itself, not the place it leads to.
    place = absolute.parent.resolve() / absolute.name if _is_link(absolute) else absolute.resolve()
    try:
        relative = place.relative_to(path.resolve())
    except ValueError as error:
        raise NotAGameDirError(f"{shown_name(target)} lies outside the game directory {path}") from error
    if is_spt_own_path(relative):
        raise ConflictError(f"cannot adopt {shown_name(relative)}: it is part of SPT itself, not a mod")
    if mod_entry_of(relative, layout) is None:
        raise NotAGameDirError(
            f"cannot adopt {shown_name(relative)}: mods are below "
            f"{layout.mods_dir.as_posix()}, {PLUGINS_DIR.as_posix()} or "
            f"{CLIENT_PATCHERS_TARGET.as_posix()}"
        )
    if not os.path.lexists(place):
        raise ModNotFoundError(f"{shown_name(relative)} does not exist in {path}")
    return relative


def describe_adoption(
    path: Path,
    layout: GameLayout,
    relative: Path,
    known: Sequence[ModInfo],
    overrides: tuple[str | None, str | None] = (None, None),
) -> ModInfo:
    """Return the mod at ``relative`` as it is listed once it is adopted.

    ``known`` are the mods there are already; ``overrides`` are a name and a
    version that win over what the mod says about itself.

    Raises:
        ConflictError: the mod cannot be managed; the message says why.
        GitError: an override contains a line break.
    """
    problem = adoption_problem(path, relative)
    if problem:
        raise ConflictError(problem)
    found = _metadata(path / relative)
    meta = ModMeta(
        name=overrides[0] or found.name,
        version=overrides[1] or found.version,
        spt_range=found.spt_range,
        author=found.author,
        guid=found.guid,
    )
    reject_multiline_metadata(meta)
    mod_type = ModType.SERVER if relative.is_relative_to(layout.mods_dir) else ModType.CLIENT
    return ModInfo(
        name=_free_name(meta.name, mod_type, known),
        version=meta.version,
        mod_type=mod_type,
        author=meta.author,
        spt_range=meta.spt_range,
        state=ModState.INSTALLED,
        commit="",
        date=UNSET_DATE,
        forge_id="",
        forge_version_id="",
        guid=meta.guid,
        source=relative.as_posix(),
    )


def adoption_step(mod: ModInfo, files: Tree) -> Step:
    """Return the step that records ``files`` as the adopted mod ``mod``."""
    return Step(message=f"mod: {mod.name} {mod.version}", trailers=build_trailers(mod), changes=files)


def adoption_problem(path: Path, relative: Path) -> str:
    """Say why the mod ``relative`` cannot be managed, empty when it can."""
    problem = _problem(path / relative)
    return f"cannot adopt {shown_name(relative)}: {problem}" if problem else ""


def _problem(target: Path) -> str:
    if _is_link(target):
        return "it is a link to another place, and sptmod only manages files in the game folder itself"
    closed: list[OSError] = []
    for entry in _entries(target, closed):
        if entry.name.casefold() == ".git":
            return "it is a developer copy that keeps a history of its own, and sptmod would damage that"
        if not is_recordable(Path(entry.name)) or entry.is_junction():
            return f"sptmod cannot record {shown_name(entry.relative_to(target.parent))!r}; rename or replace it first"
        if entry.is_file() and not is_readable(entry):
            closed.append(OSError(0, "", str(entry)))
    if closed:
        name = Path(closed[0].filename).relative_to(target.parent)
        return (
            f"{shown_name(name)} cannot be read, so sptmod could neither record it nor "
            f"bring it back. Make it readable and adopt the mod then"
        )
    return ""


def _entries(target: Path, closed: list[OSError]) -> Iterator[Path]:
    """Yield ``target`` and everything in it; folders that stay shut go to ``closed``."""
    yield target
    if target.is_dir():
        for folder, folders, files in os.walk(target, onerror=closed.append):
            yield from (Path(folder, name) for name in (*folders, *files))


def _metadata(target: Path) -> ModMeta:
    """Return what the mod says about itself, completed from its name and main DLL."""
    meta = read_package_leniently(target)
    if not (meta.version and meta.guid):
        found = _dll_metadata(target)
        meta = replace(meta, version=meta.version or found.version, guid=meta.guid or found.guid)
    name = target.name if target.is_dir() else target.stem
    readable_name = "".join(character if character.isprintable() else " " for character in name)
    return ModMeta(
        name=meta.name or readable_name.strip() or "unnamed",
        version=meta.version,
        spt_range=meta.spt_range,
        author=meta.author,
        guid=meta.guid,
    )


def _dll_metadata(target: Path) -> ModMeta:
    """Return version and identifier from the main DLL.

    What a plugin declares goes before the version of the file, which is often
    a default nobody set. Where the main DLL declares no plugin, the only one
    in the folder names the identifier.
    """
    dlls = [file for file in sorted(_entries(target, [])) if file.suffix.lower() == DLL_SUFFIX and file.is_file()]
    if not dlls:
        return ModMeta(name="", version=_UNKNOWN_VERSION)
    main = preferred_dll(dlls, target.name)[0]
    plugins = {dll: read_assembly(dll).plugins for dll in dlls}
    if plugins[main]:
        return ModMeta(name="", version=plugins[main][0].version, guid=plugins[main][0].guid)
    version = read_pe_file_version(main) or ""
    guids = {plugin.guid for found in plugins.values() for plugin in found}
    return ModMeta(
        name="",
        version=version if version and version.isprintable() else _UNKNOWN_VERSION,
        guid=guids.pop() if len(guids) == 1 else "",
    )


def _free_name(name: str, mod_type: ModType, known: Sequence[ModInfo]) -> str:
    """Return ``name``, with an addition when another mod could be mistaken for it.

    A removed mod gives its name free, but only in the same spelling.
    """
    taken = {
        mod.name.casefold()
        for mod in known
        if mod.state != ModState.REMOVED or (mod.name != name and mod.name.casefold() == name.casefold())
    }
    candidates = chain((name, f"{name} ({mod_type})"), (f"{name} ({mod_type}) {number}" for number in count(2)))
    return next(candidate for candidate in candidates if candidate.casefold() not in taken)


def _is_link(target: Path) -> bool:
    return target.is_symlink() or target.is_junction()
