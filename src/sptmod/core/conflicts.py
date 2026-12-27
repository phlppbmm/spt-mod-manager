"""File, DLL and dependency checks run before an install copies anything."""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from sptmod.core.assembly import read_assembly
from sptmod.core.game_dir import PLUGINS_DIR, detect_layout, resolve_spt_version
from sptmod.core.models import Conflict, ModInfo, ModState
from sptmod.core.modmeta import (
    DLL_SUFFIX,
    ModMeta,
    UnsupportedRangeError,
    version_matches,
)
from sptmod.core.ownership import Ledger, last_active_ledger, read_ledger
from sptmod.core.records import ensure_reachable
from sptmod.core.repo import Repo


def check_file_conflicts(
    repo: Repo, target_files: Sequence[Path], ledger: Ledger | None = None
) -> list[Conflict]:
    """Report the files of ``target_files`` that already exist in the game dir.

    ``target_files`` are game-directory-relative paths the archive wants to
    write; the game directory is ``repo.path``. Files that do not exist yet
    produce no finding. For an existing file:

    ``tracked-file``
        The file is recorded; the message names the mod owning it and ``mod``
        carries its name. A file no mod accounts for is reported with an empty
        ``mod`` and a message naming only the file.
    ``untracked-file``
        The file was put there by hand; the message hints at ``adopt``.

    Both are errors. Findings keep the order of ``target_files``. ``ledger`` is
    the present one, when the caller has read it already.

    Raises:
        GitError: git failed.
    """
    ensure_reachable(repo.path, target_files)
    present = [target for target in target_files if (repo.path / target).exists()]
    if not present:
        return []
    ledger = ledger or read_ledger(repo, detect_layout(repo.path))
    findings: list[Conflict] = []
    for target in present:
        if target not in ledger.tree:
            findings.append(
                Conflict(
                    kind="untracked-file",
                    severity="error",
                    message=(
                        f"{target.as_posix()} was put there by hand, adopt it "
                        f"as a mod or move it away first"
                    ),
                    path=target,
                )
            )
            continue
        owner = ledger.owner(target)
        message = (
            f"{target.as_posix()} is already provided by mod {owner}"
            if owner
            else f"{target.as_posix()} is already there and belongs to no mod"
        )
        findings.append(
            Conflict(
                kind="tracked-file",
                severity="error",
                message=message,
                path=target,
                mod=owner,
            )
        )
    return findings


def check_disabled_files(
    repo: Repo, target_files: Collection[Path], mods: Sequence[ModInfo], ledger: Ledger
) -> list[Conflict]:
    """Report the disabled mods without a Forge ID that ``target_files`` would keep from being enabled.

    A mod another one is in the place of already is no finding. ``ledger`` is
    the present one.

    Raises:
        GitError: git failed.
    """
    findings: list[Conflict] = []
    for mod in mods:
        if mod.state != ModState.DISABLED or mod.forge_id:
            continue
        files = last_active_ledger(repo, detect_layout(repo.path), mod.name, ledger.commits).owned(mod.name)
        displaced = sorted(files.keys() & set(target_files))
        if displaced and files.keys().isdisjoint(ledger.tree):
            findings.append(
                Conflict(
                    kind="tracked-file",
                    severity="error",
                    message=f"{displaced[0].as_posix()} belongs to the disabled mod {mod.name}",
                    path=displaced[0],
                    mod=mod.name,
                )
            )
    return findings


def check_dll_duplicates(
    game_dir: Path, target_files: Sequence[Path]
) -> list[Conflict]:
    """Report DLLs of ``target_files`` that already exist in another mod folder.

    Only ``.dll`` files below ``BepInEx/plugins`` are considered. A finding of
    kind ``dll-duplicate`` is produced for every existing DLL anywhere below
    ``BepInEx/plugins`` that has the same file name (compared
    case-insensitively) but sits in a different mod folder, meaning a
    different first path component below ``BepInEx/plugins``; a DLL directly
    in ``BepInEx/plugins`` counts as its own folder. Same folder and same file
    name is an overwrite, not a duplicate, and is left to
    :func:`check_file_conflicts`.

    Shared libraries shipped by several mods are normal, so these findings are
    always warnings. ``path`` is the existing DLL, ``mod`` the mod folder name
    it lives in, empty for a loose DLL directly in ``BepInEx/plugins``.
    """
    findings: list[Conflict] = []
    for target in target_files:
        if target.suffix.lower() != DLL_SUFFIX or not target.is_relative_to(
            PLUGINS_DIR
        ):
            continue
        for existing in sorted((game_dir / PLUGINS_DIR).rglob("*")):
            if existing.suffix.lower() != DLL_SUFFIX or not existing.is_file():
                continue
            relative = existing.relative_to(game_dir)
            folder = _mod_folder(relative)
            if relative.name.casefold() != target.name.casefold():
                continue
            if folder == _mod_folder(target):
                continue
            loose = folder == relative
            findings.append(
                Conflict(
                    kind="dll-duplicate",
                    severity="warning",
                    message=(
                        f"{target.name} is also present in {relative.as_posix()}, "
                        + (
                            "a loose plugin file"
                            if loose
                            else f"shipped by mod folder {folder.name}"
                        )
                    ),
                    path=relative,
                    mod="" if loose else folder.name,
                )
            )
    return findings


def check_dependencies(
    installed_mods: Sequence[ModInfo], package_meta: ModMeta
) -> list[Conflict]:
    """Check ``package_meta.dependencies`` against the installed mods.

    ``installed_mods`` are the mods that count as present, that is the active
    ones; the caller filters, this function does not look at states. Names are
    matched case-insensitively. Per dependency entry (name to semver range):

    ``missing-dependency``
        No mod of that name is in ``installed_mods``. Error.
    ``dependency-version``
        A mod of that name exists but its version is outside the range. The
        message names the required range and the installed version. Error.

    An entry whose range or whose installed version the matcher does not
    understand (``UnsupportedRangeError``) is reported as a
    ``dependency-version`` warning instead of an error: an unevaluable range
    must not block an install. An empty range matches every version.
    """
    by_name = {mod.name.casefold(): mod for mod in installed_mods}
    findings: list[Conflict] = []
    for name, range_spec in package_meta.dependencies.items():
        requirement = f"{name} {range_spec}".strip()
        installed = by_name.get(name.casefold())
        if installed is None:
            findings.append(
                Conflict(
                    kind="missing-dependency",
                    severity="error",
                    message=f"requires {requirement}, which is not installed",
                    mod=name,
                )
            )
            continue
        try:
            satisfied = version_matches(installed.version, range_spec)
        except UnsupportedRangeError:
            findings.append(
                Conflict(
                    kind="dependency-version",
                    severity="warning",
                    message=(
                        f"cannot check {requirement} against the installed "
                        f"version {installed.version}"
                    ),
                    mod=name,
                )
            )
            continue
        if not satisfied:
            findings.append(
                Conflict(
                    kind="dependency-version",
                    severity="error",
                    message=(
                        f"requires {requirement}, installed is {installed.version}"
                    ),
                    mod=name,
                )
            )
    return findings


def check_spt_compat(spt_version: str, spt_range: str, *, server_dll: Path | None = None) -> list[Conflict]:
    """Check the detected SPT version against the mod's ``sptVersion`` range.

    Returns at most one finding of kind ``spt-version``, usually a warning,
    because published ranges are routinely stricter than reality. Returns no
    finding when ``spt_version`` or ``spt_range`` is empty, when the version is
    unknown, or when the version satisfies the range. A range the matcher does
    not understand yields a warning naming the range.

    ``server_dll`` is the DLL a server of SPT 5 reads the range from. A version
    outside of it is an error then, because that server loads no server mod at
    all when it rejects one.
    """
    if not spt_version or not spt_range or not _is_version(spt_version):
        return []
    try:
        satisfied = version_matches(spt_version, spt_range)
    except UnsupportedRangeError:
        return [
            Conflict(
                kind="spt-version",
                severity="warning",
                message=(
                    f"cannot check the SPT range {spt_range!r} against the "
                    f"installed SPT {spt_version}"
                ),
            )
        ]
    if satisfied:
        return []
    if server_dll is not None:
        return [
            Conflict(
                kind="spt-version",
                severity="error",
                message=(
                    f"the server mod {server_dll.name} is for SPT {spt_range}, installed is SPT {spt_version}, "
                    f"and the SPT server would then load none of the server mods"
                ),
                path=server_dll,
            )
        ]
    return [
        Conflict(
            kind="spt-version",
            severity="warning",
            message=(
                f"the mod declares SPT {spt_range}, installed is SPT {spt_version}"
            ),
        )
    ]


def check_server_mods(repo: Repo, sources: Mapping[Path, Path]) -> list[Conflict]:
    """Report the server mods among ``sources`` the installed SPT would reject.

    ``sources`` maps game-directory-relative paths to the extracted files. A
    DLL that does not declare a range is no finding, and in a folder of SPT 4
    nothing is checked.

    Raises:
        GitError: git failed.
    """
    layout = detect_layout(repo.path)
    if not layout.is_il2cpp:
        return []
    version = resolve_spt_version(layout, repo) or ""
    return [
        finding
        for target, source in sources.items()
        if target.is_relative_to(layout.mods_dir) and target.suffix.lower() == DLL_SUFFIX
        for spt_range in sorted(read_assembly(source).spt_ranges)
        for finding in check_spt_compat(version, spt_range, server_dll=target)
    ]


def report_settings_left_out(settings: Sequence[Path]) -> list[Conflict]:
    """Say which settings files of an archive are not installed, and what to do.

    ``settings`` are the files it ships below ``BepInEx/config``. That folder
    belongs to the player, so at most one finding results, always a warning.
    """
    if not settings:
        return []
    return [
        Conflict(
            kind="untracked-file",
            severity="warning",
            message=(
                f"The mod comes with settings sptmod does not install: "
                f"{', '.join(file.as_posix() for file in settings)}. The mod creates "
                f"its settings when the game starts; to use these ones, copy them "
                f"into the game folder by hand"
            ),
            path=settings[0],
        )
    ]


def apply_force(
    conflicts: Sequence[Conflict], force: bool, protected: Collection[str] = ()
) -> list[Conflict]:
    """Return ``conflicts`` with every error downgraded to a warning.

    Without ``force`` the findings are returned unchanged, and so are the ones
    about files of the mods ``protected`` in any case. This is the only
    place where ``force`` changes a severity: the check functions themselves
    always report the natural severity of a finding.
    """
    if not force:
        return list(conflicts)
    return [
        replace(finding, severity="warning")
        if finding.severity == "error" and not is_protected(finding, protected)
        else finding
        for finding in conflicts
    ]


def is_protected(finding: Conflict, protected: Collection[str]) -> bool:
    """Return whether ``finding`` is about files of one of the mods ``protected``."""
    return finding.kind == "tracked-file" and finding.mod in protected


def _mod_folder(plugin_file: Path) -> Path:
    """Return the mod folder of a plugin file below BepInEx/plugins."""
    return PLUGINS_DIR / plugin_file.relative_to(PLUGINS_DIR).parts[0]


def _is_version(text: str) -> bool:
    """Return whether ``text`` is a valid semantic version string."""
    try:
        version_matches(text, "")
    except UnsupportedRangeError:
        return False
    return True
