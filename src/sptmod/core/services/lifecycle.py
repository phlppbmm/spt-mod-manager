"""The life of an installed mod: remove, disable, enable and adopt.

Removing and toggling work on the files a mod owns and leave everything else in
place; adopting takes files that are already in the game directory and puts them
under management without moving them.
"""

import os.path
from dataclasses import dataclass, field, replace
from pathlib import Path

from sptmod.core.change import Step, apply_change
from sptmod.core.errors import (
    ConflictError,
    ModNotFoundError,
    NotAGameDirError,
)
from sptmod.core.game_dir import (
    PLUGINS_DIR,
    detect_layout,
    is_spt_own_path,
)
from sptmod.core.models import (
    ACTIVE_STATES,
    ModInfo,
    ModState,
    ModType,
)
from sptmod.core.modmeta import (
    PACKAGE_JSON_NAME,
    InvalidMetadataError,
    ModMeta,
    build_trailers,
    meta_from_dll,
    read_package_json,
)
from sptmod.core.ownership import handover_trailers, last_active_ledger, read_ledger
from sptmod.core.records import TreeEntry
from sptmod.core.repo import Repo
from sptmod.core.services.common import (
    UNSET_DATE,
    current_mods,
    mod_prefix_of,
    resolve_mod,
)
from sptmod.core.services.install_archive import (
    reject_multiline_metadata,
)
from sptmod.core.services.profiles import (
    CleanupResult,
    PreparedCleanup,
    apply_with_cleanup,
    check_profile_residue,
    prepare_cleanup,
)
from sptmod.core.services.removal import plan_removal, provided_elsewhere
from sptmod.core.services.state import (
    ensure_installable,
)
from sptmod.core.workspace import (
    game_lock,
)

# The public surface of this module: the service functions behind the CLI and
# the RPC adapter, their result types, and the constants consumers read.


@dataclass(frozen=True)
class RemoveResult:
    """Outcome of :func:`remove_mod`.

    ``warnings`` holds db file read/parse errors from ID collection, each
    naming the file and the error. ``cleanup`` reports the profile cleanup
    that ran with the removal, and is absent when none was asked for.
    """

    name: str
    commit: str
    files: list[Path] = field(default_factory=list[Path])
    warnings: list[str] = field(default_factory=list[str])
    cleanup: CleanupResult | None = None


@dataclass(frozen=True)
class ToggleResult:
    """Outcome of :func:`disable_mod` and :func:`enable_mod`.

    A no-op leaves ``commit`` and ``files`` empty and explains itself in
    ``notice``; ``state`` then holds the state the mod already had.
    """

    name: str
    state: ModState
    commit: str = ""
    files: list[Path] = field(default_factory=list[Path])
    notice: str = ""


@dataclass(frozen=True)
class AdoptResult:
    """Outcome of :func:`adopt_mod`."""

    mod: ModInfo
    files: list[Path] = field(default_factory=list[Path])


def remove_mod(
    path: Path, name: str, force: bool = False, clean_profiles: bool = False
) -> RemoveResult:
    """Remove the active mod ``name`` from the game directory at ``path``.

    Checks the player profiles for residue of the mod, then deletes every file
    the mod owns, whichever of its versions brought it, together with what it
    wrote itself while the game ran. Files it was written over come back. The
    commit carries the trailers ``Mod: <name>`` and ``Mod-State: removed``.
    When a later mod provides files of this one, nothing is changed and the
    error lists those files and mods.

    With ``clean_profiles`` the profiles are cleaned of the mod first, as
    :func:`clean_profile` does it and reported in
    :attr:`RemoveResult.cleanup`; either both happen or neither. The residue check is then skipped: what
    survives a cleanup is what no cleanup can attribute, and blocking the
    removal on it would defeat the purpose.

    Args:
        path: The tracked game directory.
        name: The name of the active mod to remove; matched case-insensitively.
        force: Ignore profile residues and remove anyway.
        clean_profiles: Clean the mod's content from the profiles before
            removing it, backing up and snapshotting the changes.

    Returns:
        The commit hash, affected files, warnings, and the cleanup result
        if profiles were cleaned.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory, or the profiles
            cannot be cleaned because SPT's own database cannot be read.
        ModNotFoundError: no active mod matches ``name``.
        AmbiguousModError: several mods match ``name``; the error lists them.
        ProfileResidueError: a profile still references content of the mod and
            neither ``force`` nor ``clean_profiles`` is set.
        DirtyTreeError: the working tree has uncommitted or untracked changes.
        GameRunningError: the SPT server or client is running.
        ModFileWriteError: a profile could not be backed up, or a file could
            not be written or deleted; nothing has changed then.
        ConflictError: a later mod provides files of this one; names them and
            the mods providing them.
        GitError: git failed.
    """
    repo = Repo(path)
    with game_lock(path, f"removing {name}"):
        ensure_installable(repo)

        active = [mod for mod in current_mods(repo) if mod.state in ACTIVE_STATES]
        mod = resolve_mod(active, name)
        removal = plan_removal(repo, detect_layout(path), mod, ModState.REMOVED)
        prepared = prepare_cleanup(repo, mod) if clean_profiles else None
        warnings = (
            list(prepared.result.warnings)
            if prepared is not None
            else check_profile_residue(repo, mod, force)
        )
        done, commits = apply_with_cleanup(
            repo,
            f"removing {mod.name}",
            prepared or PreparedCleanup(CleanupResult(mod=mod.name)),
            [removal.step],
            discard=removal.runtime_data,
        )

    return RemoveResult(
        name=mod.name,
        commit=commits[-1],
        files=[mod_file.path for mod_file in repo.show_files(commits[-1])],
        warnings=warnings,
        cleanup=done if clean_profiles else None,
    )


def disable_mod(path: Path, name: str) -> ToggleResult:
    """Disable the active mod ``name`` in the game directory at ``path``.

    Deletes the files of the mod the way :func:`remove_mod` does, with the
    trailers ``Mod: <name>`` and ``Mod-State: disabled``; the history keeps
    them for :func:`enable_mod`. There is no ``.disabled``
    folder; the state of a mod is the state of its youngest commit.

    A mod that is not active is left untouched and reported as a no-op through
    ``notice``.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory.
        ModNotFoundError: no mod named ``name`` was ever installed.
        AmbiguousModError: several mods match ``name``; the error lists them.
        DirtyTreeError: the working tree has uncommitted or untracked changes.
        GameRunningError: the SPT server or client is running.
        ConflictError: a later mod provides files of this one; names them and
            the mods providing them.
        ModFileWriteError: a file could not be deleted; nothing has changed.
        GitError: git failed.
    """
    repo = Repo(path)
    with game_lock(path, f"disabling {name}"):
        mod = resolve_mod(current_mods(repo), name)
        if mod.state not in ACTIVE_STATES:
            return ToggleResult(
                name=mod.name,
                state=mod.state,
                notice=f"{mod.name} is already {mod.state}, nothing to disable",
            )
        ensure_installable(repo)

        removal = plan_removal(repo, detect_layout(path), mod, ModState.DISABLED)
        commit_hash = apply_change(
            repo,
            f"disabling {mod.name}",
            [removal.step],
            discard=removal.runtime_data,
        )[-1]

    return ToggleResult(
        name=mod.name,
        state=ModState.DISABLED,
        commit=commit_hash,
        files=[mod_file.path for mod_file in repo.show_files(commit_hash)],
    )


def enable_mod(path: Path, name: str) -> ToggleResult:
    """Enable the disabled mod ``name`` in the game directory at ``path``.

    Puts every file the mod owned when it was disabled back with the content it
    had then, edited settings included, so the version the mod was last updated
    to returns. The commit carries the full trailer set with
    ``Mod-State: enabled``.

    A mod that is not disabled is left untouched and reported as a no-op
    through ``notice``.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory.
        ModNotFoundError: no mod named ``name`` was ever installed.
        AmbiguousModError: several mods match ``name``; the error lists them.
        DirtyTreeError: the working tree has uncommitted or untracked changes.
        GameRunningError: the SPT server or client is running.
        ConflictError: files of the mod are provided by another mod by now, or
            were put there by hand; names them.
        ModFileWriteError: a file could not be written; nothing has changed.
        GitError: git failed.
    """
    repo = Repo(path)
    with game_lock(path, f"enabling {name}"):
        mod = resolve_mod(current_mods(repo), name)
        if mod.state != ModState.DISABLED:
            return ToggleResult(
                name=mod.name,
                state=mod.state,
                notice=f"{mod.name} is {mod.state}, not disabled, nothing to enable",
            )
        ensure_installable(repo)

        files = _files_to_restore(repo, mod)
        now = read_ledger(repo, detect_layout(path))
        commit_hash = apply_change(
            repo,
            f"enabling {mod.name}",
            [
                Step(
                    message=f"mod: {mod.name} {mod.version}",
                    trailers={
                        **build_trailers(replace(mod, state=ModState.ENABLED)),
                        **handover_trailers(now, mod.name, files),
                    },
                    # Files an older version left behind make way.
                    changes={**dict.fromkeys(now.owned(mod.name)), **files},
                )
            ],
        )[-1]

    return ToggleResult(
        name=mod.name,
        state=ModState.ENABLED,
        commit=commit_hash,
        files=[mod_file.path for mod_file in repo.show_files(commit_hash)],
    )


def adopt_mod(
    path: Path,
    target: Path,
    name_override: str | None = None,
    version_override: str | None = None,
) -> AdoptResult:
    """Take the untracked mod ``target`` into the repository at ``path``.

    ``target`` is a mod folder or a single DLL below the server mod directory
    or ``BepInEx/plugins``, given absolute or relative to the game directory.
    Metadata comes from ``package.json`` for a mod folder and from the file
    name for a bare DLL, which needs ``version_override`` to carry a version;
    both overrides win over what was found.

    Commits the files below ``target`` as a regular install commit
    ``mod: <name> <version>`` with the full trailer set, ``Mod-State:
    installed`` and ``Mod-Source`` set to the game-directory-relative path, so
    the mod afterwards appears in :func:`list_mods` and :func:`mod_files`.
    Only those files are staged; other pending changes stay untouched and the
    working tree may be dirty, which it is after an :func:`init_game_dir` of an
    installation that already had mods.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory, or ``target``
            lies outside it or below none of the mod paths.
        ModNotFoundError: ``target`` does not exist.
        ConflictError: ``target`` is part of SPT itself, an active mod already
            provides it, even when it also holds untracked files, or it is
            tracked without belonging to a mod.
        InvalidMetadataError: neither ``package.json`` nor the overrides supply
            a name and a version.
        GitError: git failed or metadata contains invalid trailer values.
    """
    with game_lock(path, f"adopting {target.name}"):
        return adopt_mod_at(path, target, name_override, version_override)


def adopt_mod_at(
    path: Path,
    target: Path,
    name_override: str | None = None,
    version_override: str | None = None,
) -> AdoptResult:
    """Adopt ``target`` without taking the lock of the game directory."""
    layout = detect_layout(path)
    repo = Repo(path)
    relative = _relative_target(path, target)
    if is_spt_own_path(relative):
        raise ConflictError(
            f"cannot adopt {relative.as_posix()}: it is part of SPT itself, not a mod"
        )
    if mod_prefix_of(relative, layout) is None:
        raise NotAGameDirError(
            f"cannot adopt {relative.as_posix()}: it is below neither "
            f"{layout.mods_dir.as_posix()} nor {PLUGINS_DIR.as_posix()}"
        )
    if not (path / relative).exists():
        raise ModNotFoundError(f"{relative.as_posix()} does not exist in {path}")

    active = {mod.name for mod in current_mods(repo) if mod.state in ACTIVE_STATES}
    ledger = read_ledger(repo, layout)
    owner = next(
        (
            ledger.owner(file)
            for file in ledger.layers
            if file.is_relative_to(relative) and ledger.owner(file) in active
        ),
        "",
    )
    if owner:
        raise ConflictError(
            f"cannot adopt {relative.as_posix()}: it is already provided by {owner}"
        )

    files = repo.untracked_under(relative)
    if not files:
        raise ConflictError(
            f"cannot adopt {relative.as_posix()}: it holds no untracked files"
        )

    meta = _adopt_meta(path, relative, name_override, version_override)
    draft = ModInfo(
        name=meta.name,
        version=meta.version,
        mod_type=(
            ModType.SERVER
            if relative.is_relative_to(layout.mods_dir)
            else ModType.CLIENT
        ),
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
    commit_hash = repo.commit(
        f"mod: {meta.name} {meta.version}",
        trailers=build_trailers(draft),
        paths=files,
    )
    committed = repo.log()[0]
    return AdoptResult(
        mod=replace(draft, commit=commit_hash, date=committed.date), files=files
    )


def _files_to_restore(repo: Repo, mod: ModInfo) -> dict[Path, TreeEntry]:
    """Return the files ``mod`` had when it was disabled.

    Raises:
        ConflictError: some of them are provided by somebody else by now, or
            were put there by hand.
        GitError: git failed.
    """
    layout = detect_layout(repo.path)
    before = last_active_ledger(repo, layout, mod.name)
    now = read_ledger(repo, layout)
    taken: dict[Path, str] = {}
    by_hand: list[str] = []
    files = {path: before.tree[path] for path in (*before.owned(mod.name), *before.shared(mod.name))}
    for path, entry in files.items():
        if path in now.tree and now.owner(path) == mod.name:
            continue
        if path in now.tree:
            # The very file the mod was written over before may be so again.
            owner = now.owner(path)
            beneath = before.beneath(path, {owner})
            own = next(layer for layer in before.layers[path] if layer.owner == mod.name)
            if (beneath and now.tree[path] == beneath.entry) or (owner and now.tree[path].blob == entry.blob):
                continue
            if owner and own.is_same_file(now.layers[path][-1]):
                files[path] = now.tree[path]
            else:
                taken[path] = owner
        elif os.path.lexists(repo.path / path):
            by_hand.append(path.as_posix())
    if taken:
        raise provided_elsewhere(f"cannot enable {mod.name}", taken)
    if by_hand:
        raise ConflictError(
            f"cannot enable {mod.name}: {', '.join(by_hand)} was put there by "
            f"hand, move it out of the game folder first"
        )
    return files


def _relative_target(path: Path, target: Path) -> Path:
    """Return ``target`` relative to the game directory ``path``.

    Raises:
        NotAGameDirError: ``target`` lies outside ``path``.
    """
    absolute = target if target.is_absolute() else path / target
    try:
        return absolute.resolve().relative_to(path.resolve())
    except ValueError as error:
        raise NotAGameDirError(
            f"{target} lies outside the game directory {path}"
        ) from error


def _adopt_meta(
    path: Path, relative: Path, name_override: str | None, version_override: str | None
) -> ModMeta:
    """Read the metadata of the adoption target ``relative``.

    Uses ``package.json`` where the target has one and the file name otherwise,
    which is why a bare DLL needs a version override.

    Raises:
        InvalidMetadataError: name or version stay empty.
    """
    if (path / relative / PACKAGE_JSON_NAME).is_file():
        meta = read_package_json(path / relative)
    else:
        meta = meta_from_dll(relative, name_override, version_override)
    resolved = replace(
        meta,
        name=name_override or meta.name,
        version=version_override or meta.version,
    )
    if not resolved.name or not resolved.version:
        raise InvalidMetadataError(
            f"cannot adopt {relative.as_posix()}: it has no {PACKAGE_JSON_NAME}, "
            f"pass --name and --version"
        )
    reject_multiline_metadata(resolved)
    return resolved
