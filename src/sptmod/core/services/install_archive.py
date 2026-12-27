"""Installing a mod from a local archive file.

The archive is unpacked into a staging directory, checked against the mods that
are already installed and then committed in one go. Everything the manager
learns about the mod -- name, version, type -- comes from the archive itself.
"""

import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from sptmod.core.archive import (
    ArchiveLayout,
    extract,
    find_anchor,
)
from sptmod.core.assembly import read_assembly
from sptmod.core.change import Step, apply_change, record_files
from sptmod.core.conflicts import (
    apply_force,
    check_dependencies,
    check_disabled_files,
    check_dll_duplicates,
    check_file_conflicts,
    check_server_mods,
    check_spt_compat,
    report_settings_left_out,
)
from sptmod.core.errors import (
    ConflictError,
    DependencyError,
    GitError,
)
from sptmod.core.game_dir import (
    GameLayout,
    detect_layout,
    resolve_spt_version,
)
from sptmod.core.models import (
    ACTIVE_STATES,
    Conflict,
    ModInfo,
    ModState,
    ModType,
    Progress,
)
from sptmod.core.modmeta import (
    PACKAGE_JSON_NAME,
    InvalidMetadataError,
    ModMeta,
    build_trailers,
    meta_from_dll,
    read_package_json,
)
from sptmod.core.ownership import Ledger, handover_trailers, present_ledger
from sptmod.core.records import folded
from sptmod.core.repo import Repo
from sptmod.core.services.common import (
    DEPENDENCY_KINDS,
    UNSET_DATE,
    InstallStep,
    blocked_message,
    for_game_layout,
    layout_sources,
    mods_in,
    report_step,
    resolve_active_mod,
    unlinked_mods,
)
from sptmod.core.services.kept_files import plan_return, report_not_put_back
from sptmod.core.services.removal import Removal, plan_removal, secure_unmanaged
from sptmod.core.services.state import (
    check_installable,
    ensure_installable,
)
from sptmod.core.workspace import (
    game_lock,
    staging_dir,
)

# The public surface of this module: the service functions behind the CLI and
# the RPC adapter, their result types, and the constants consumers read.


@dataclass(frozen=True)
class InstallResult:
    """Outcome of :func:`install_from_archive`.

    ``warnings`` holds the non-blocking findings of the conflict checks,
    including the ones ``force`` downgraded from errors, and names the files
    kept of an earlier installation that could not be put back.
    """

    mod: ModInfo
    files: list[Path] = field(default_factory=list[Path])
    warnings: list[Conflict] = field(default_factory=list[Conflict])


@dataclass(frozen=True)
class InstallOptions:
    """What :func:`install_archive` is told besides the archive itself.

    ``replaces`` names an active mod that is taken out in the same change.
    ``is_dependency`` marks a mod nobody asked for by name: ``force`` does not
    let it take the place of a mod without a Forge ID. The other fields are the
    parameters of :func:`install_from_archive`.
    """

    name_override: str | None = None
    version_override: str | None = None
    force: bool = False
    forge_id: str = ""
    forge_version_id: str = ""
    source: str | None = None
    replaces: str = ""
    is_dependency: bool = False


def install_from_archive(
    path: Path,
    archive: Path,
    name_override: str | None = None,
    version_override: str | None = None,
    force: bool = False,
    progress: Progress | None = None,
    *,
    forge_id: str = "",
    forge_version_id: str = "",
    source: str | None = None,
) -> InstallResult:
    """Install the mod archive ``archive`` into the game directory ``path``.

    The shared install core, also used by the Forge path. Steps, each reported
    through ``progress`` in the order of ``INSTALL_STEPS``:

    ``check``
        The working tree is clean and neither server nor client is running.
    ``extract``
        The archive is unpacked into a temporary directory, which is removed
        again on success and on failure.
    ``anchor``
        The mod trees are located inside the extraction and the mod type is
        determined.
    ``metadata``
        ``package.json`` for server and hybrid mods, DLL file name for
        client-only mods. Trailers are validated pre-copy to prevent
        half-installed states. ``name_override`` and ``version_override``
        override extracted values.
    ``conflicts``
        File, DLL and dependency checks, whether a mod of that name is
        already installed, and whether a mod from the Forge would replace
        another, disabled mod of that name; ``force`` downgrades them to
        warnings.
    ``copy``
        The anchored files are copied into the game directory.
    ``commit``
        One commit ``mod: <name> <version>`` with the full set of mod trailers,
        ``Mod-State: installed`` and ``Mod-Source`` set to the archive file
        name, or to ``source`` where the caller passes one: the Forge release
        link for a Forge install, the project folder for a local one.

    Files the player or the game had created in a folder the mod uses come back
    without being recorded, whichever mod they were kept with.

    An install that fails leaves the game directory as it was, overwritten
    files included.

    ``forge_id`` and ``forge_version_id`` are written as ``Mod-Forge-Id`` and
    ``Mod-Forge-Version-Id``; :func:`install_mod` fills them from the install
    plan. Every other caller installs a mod the Forge is never asked about:
    nothing guesses a Forge mod from the name and the version, so a fork
    cannot inherit the identity of the mod it was forked from.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory.
        DirtyTreeError: the working tree has uncommitted or untracked changes.
        GameRunningError: the SPT server or client is running.
        ArchiveError: the archive is unreadable, unsafe, has no anchor or
            holds no mod file.
        InvalidMetadataError: mandatory mod metadata is missing.
        ConflictError: a file or DLL conflict, or another mod of that name,
            blocks the install and ``force`` is not set.
        DependencyError: a required dependency is missing or has an
            incompatible version and ``force`` is not set.
        ModFileWriteError: a file of the mod could not be written into the
            game directory; the previous files are in place.
        GitError: git failed or metadata contains invalid trailer values.
    """
    return install_archive(
        path,
        archive,
        InstallOptions(
            name_override=name_override,
            version_override=version_override,
            force=force,
            forge_id=forge_id,
            forge_version_id=forge_version_id,
            source=source,
        ),
        progress,
    )


def install_archive(
    path: Path, archive: Path, options: InstallOptions, progress: Progress | None
) -> InstallResult:
    """Install ``archive`` as :func:`install_from_archive` describes it.

    With ``options.replaces`` that mod goes and the new one comes in a single
    change: when it fails, the previous mod is untouched.
    """
    game_layout = detect_layout(path)
    repo = Repo(path)
    report_step(
        progress, InstallStep.CHECK, "checking the working tree and running processes"
    )
    check_installable(repo)

    with tempfile.TemporaryDirectory(prefix="sptmod-", dir=staging_dir()) as temp_name:
        temp = Path(temp_name)
        report_step(progress, InstallStep.EXTRACT, f"extracting {archive.name}")
        extract(archive, temp)

        report_step(progress, InstallStep.ANCHOR, "searching the mod anchor")
        layout = for_game_layout(find_anchor(temp, has_server_patchers=game_layout.is_il2cpp), game_layout)

        report_step(progress, InstallStep.METADATA, "reading the mod metadata")
        meta = read_meta(
            layout,
            game_layout.mods_dir,
            options.name_override,
            options.version_override,
            archive,
        )

        with game_lock(path, f"installing {meta.name}", progress):
            ledger = present_ledger(repo, game_layout, ensure_installable(repo))

            report_step(
                progress, InstallStep.CONFLICTS, "checking conflicts and dependencies"
            )
            removal = _plan_replacement(repo, game_layout, ledger, options.replaces, layout.files)
            warnings = _check_install_conflicts(
                repo, ledger, layout, meta, options, removal
            )

            report_step(
                progress, InstallStep.COPY, f"copying {len(layout.files)} files"
            )
            report_step(
                progress, InstallStep.COMMIT, f"committing {meta.name} {meta.version}"
            )
            draft = ModInfo(
                name=meta.name,
                version=meta.version,
                mod_type=layout.mod_type,
                author=meta.author,
                spt_range=meta.spt_range,
                state=ModState.INSTALLED,
                commit="",
                date=UNSET_DATE,
                forge_id=options.forge_id,
                forge_version_id=options.forge_version_id,
                guid=meta.guid,
                source=archive.name if options.source is None else options.source,
            )
            files = record_files(repo, layout_sources(layout))
            secured = secure_unmanaged(
                repo, game_layout, ledger, meta.name, files, () if removal is None else removal.kept
            )
            before = [*(removal.steps if removal else []), *([secured] if secured else [])]
            install = Step(
                message=f"mod: {meta.name} {meta.version}",
                trailers={
                    **build_trailers(draft),
                    **handover_trailers(
                        ledger,
                        meta.name,
                        files,
                        leaving={file: entry for step in before for file, entry in step.changes.items()},
                    ),
                },
                changes=files,
            )
            returning = plan_return(repo, game_layout, ledger, meta.name, [*before, install], removal)
            commit_hash = apply_change(
                repo,
                f"installing {meta.name}",
                returning.steps,
                discard=[] if removal is None else list(removal.kept),
                unrecorded=returning.unrecorded,
                emptied=[] if removal is None else removal.folders,
                present=ledger,
            )[-1]
            committed = repo.commit_info(commit_hash)
    report_step(
        progress,
        InstallStep.COMMIT,
        f"installed {meta.name} {meta.version}",
        percent=100,
    )
    return InstallResult(
        mod=replace(draft, commit=commit_hash, date=committed.date),
        files=list(layout.files),
        warnings=[
            *warnings,
            *report_settings_left_out(layout.settings),
            *report_not_put_back(meta.name, returning.still_kept),
        ],
    )


def _plan_replacement(
    repo: Repo, game_layout: GameLayout, ledger: Ledger, replaces: str, files: Sequence[Path]
) -> Removal | None:
    """Return how the mod ``replaces`` makes way for ``files``, or ``None`` when none is replaced."""
    if not replaces:
        return None
    same = [known for known in mods_in(ledger.commits) if known.name == replaces]
    mod = resolve_active_mod(same, replaces)
    return plan_removal(repo, game_layout, ledger, mod, ModState.REMOVED, files)


def _check_install_conflicts(
    repo: Repo,
    ledger: Ledger,
    layout: ArchiveLayout,
    meta: ModMeta,
    options: InstallOptions,
    removal: Removal | None,
) -> list[Conflict]:
    """Seam for the file, DLL and dependency checks of ``core.conflicts``.

    Runs the file, DLL, dependency and SPT-compatibility checks, applies
    ``force`` to their findings and returns the remaining warnings. Blocking
    findings raise ``ConflictError`` for file and DLL problems and
    ``DependencyError`` for dependency problems; both carry the complete list
    of findings, warnings included. A mod that is replaced by this install,
    and every file that is or goes with it, is no finding. Neither is an unedited
    file an earlier installation of the same mod left behind. What a dependency
    would take from a mod without a Forge ID blocks also with ``force``.
    """
    mods = mods_in(ledger.commits)
    active = [
        mod
        for mod in mods
        if mod.state in ACTIVE_STATES and mod.name != options.replaces
    ]
    leaving: set[Path] = set()
    going: set[str] = set()
    staying: list[Path] = []
    if removal is not None:
        leaving = set(removal.steps[-1].changes)
        staying = removal.staying
        going = {folded(file) for file in removal.kept}
    is_back = all(mod.name != meta.name for mod in active)
    file_findings = [
        finding
        for finding in check_file_conflicts(repo, layout.files, ledger)
        if finding.path not in leaving
        and finding.path not in staying
        and not (finding.path and folded(finding.path) in going)
        and not (is_back and finding.mod == meta.name and finding.path and ledger.is_as_delivered(finding.path))
    ]
    protected = unlinked_mods(mods) if options.is_dependency else set[str]()
    findings = apply_force(
        [
            *file_findings,
            *_check_same_name(ledger, active, meta.name, file_findings),
            *_check_disabled_same_name(mods, meta.name, options.forge_id),
            *(check_disabled_files(repo, layout.files, mods, ledger) if options.is_dependency else []),
            *[
                finding
                for finding in check_dll_duplicates(repo.path, layout.files)
                if finding.path not in leaving
            ],
            *check_dependencies(active, meta),
            *check_spt_compat(
                resolve_spt_version(detect_layout(repo.path), repo) or "", meta.spt_range
            ),
            *check_server_mods(repo, layout_sources(layout)),
        ],
        options.force,
        protected,
    )
    blocking = [finding for finding in findings if finding.severity == "error"]
    files = [finding for finding in blocking if finding.kind not in DEPENDENCY_KINDS]
    if files:
        raise ConflictError(blocked_message(meta.name, blocking, protected), findings)
    if blocking:
        raise DependencyError(blocked_message(meta.name, blocking), findings)
    return findings


def _check_same_name(
    ledger: Ledger,
    active: Sequence[ModInfo],
    name: str,
    file_findings: Sequence[Conflict],
) -> list[Conflict]:
    """Report an active mod that has the name already, in other files.

    Two mods of one name could not be told apart afterwards. Where the files
    are the same ones, ``file_findings`` names that mod already.
    """
    known = next((mod for mod in active if mod.name.casefold() == name.casefold()), None)
    if known is None or any(finding.mod == known.name for finding in file_findings):
        return []
    files = ledger.owned(known.name)
    return [
        Conflict(
            kind="tracked-file",
            severity="error",
            message=(
                f"a mod named {known.name} is already installed in other "
                f"files, remove it first"
            ),
            path=min(files, default=None),
            mod=known.name,
        )
    ]


def _check_disabled_same_name(mods: Sequence[ModInfo], name: str, forge_id: str) -> list[Conflict]:
    """Report the disabled mods of that name a mod from the Forge would replace.

    Only the mod installed last under a name can be enabled again. The same
    Forge mod may take the place of its disabled self, and an archive without
    a Forge ID is one the player picked to do so.
    """
    if not forge_id:
        return []
    return [
        Conflict(
            kind="tracked-file",
            severity="error",
            message=(
                f"the disabled mod {mod.name} has the same name and would be "
                f"replaced, enable and remove it first"
            ),
            mod=mod.name,
        )
        for mod in mods
        if mod.state == ModState.DISABLED and mod.name.casefold() == name.casefold() and mod.forge_id != forge_id
    ]


def read_meta(
    layout: ArchiveLayout,
    mods_dir: Path,
    name_override: str | None,
    version_override: str | None,
    archive: Path,
) -> ModMeta:
    """Return the metadata of the extracted archive, with the overrides applied.

    Raises:
        InvalidMetadataError: no metadata source exists, or a value would
            break the git trailers it is written to.
    """
    if layout.mod_type == ModType.CLIENT:
        meta = _dll_meta(layout, name_override, version_override, archive.stem)
    else:
        mod_dir = _server_mod_dir(layout, mods_dir)
        if mod_dir is not None:
            meta = read_package_json(mod_dir)
        else:
            # Real server mods regularly ship no package.json at all, just a
            # DLL and data folders; the DLL name or the overrides carry the
            # metadata then.
            meta = _dll_meta(layout, name_override, version_override, archive.stem)
            if not (name_override or meta.name):
                raise InvalidMetadataError(
                    f"{archive.name} carries no {PACKAGE_JSON_NAME} below "
                    f"{mods_dir.as_posix()} and no DLL to derive a name from; "
                    f"pass a name and a version"
                )
    resolved = replace(
        meta,
        name=name_override or meta.name,
        version=version_override or meta.version,
    )
    reject_multiline_metadata(resolved)
    return resolved


def reject_multiline_metadata(meta: ModMeta) -> None:
    """Reject metadata that git would refuse as a trailer value.

    Runs before anything is prepared, so the message can name the field.
    """
    for field_name, value in (
        ("name", meta.name),
        ("version", meta.version),
        ("author", meta.author),
        ("sptVersion", meta.spt_range),
        ("guid", meta.guid),
    ):
        if "\n" in value or "\r" in value:
            raise GitError(
                f"mod metadata field {field_name!r} must not contain line breaks"
            )


def _server_mod_dir(layout: ArchiveLayout, mods_dir: Path) -> Path | None:
    """Return the mod folder carrying the ``package.json``, if the archive has one."""
    sources = [
        mapping.source for mapping in layout.mappings if mapping.target == mods_dir
    ]
    for source in sources:
        for child in sorted(source.iterdir()):
            if (child / PACKAGE_JSON_NAME).is_file():
                return child
    return None


def _dll_meta(
    layout: ArchiveLayout,
    name_override: str | None,
    version_override: str | None,
    archive_stem: str,
) -> ModMeta:
    dlls = [path for path in layout.files if path.suffix.lower() == ".dll"]
    if not dlls:
        return ModMeta(name=name_override or "", version=version_override or "")
    dll, derived_name = preferred_dll(dlls, archive_stem)
    plugins = read_assembly(layout_sources(layout)[dll]).plugins
    return replace(
        meta_from_dll(dll, name_override or derived_name, version_override),
        guid=plugins[0].guid if plugins else "",
    )


def preferred_dll(dlls: Sequence[Path], archive_stem: str) -> tuple[Path, str]:
    """Pick the DLL naming the mod and the name it yields.

    Plugin folders ship helper assemblies next to the main DLL, so the archive
    file name decides: the longest DLL stem -- or dot-separated segment of one
    -- that occurs in it wins (``Tyfon-UIFixes-6.0.2.zip`` with
    ``Tyfon.UIFixes.dll`` and ``Tyfon.UIFixes.Net.dll`` yields ``UIFixes``).
    Without any match the first DLL and its full stem are used.
    """
    lowered_stem = archive_stem.lower()
    matches = [
        (candidate, dll)
        for dll in dlls
        for candidate in (dll.stem, *dll.stem.split("."))
        if candidate and candidate.lower() in lowered_stem
    ]
    if not matches:
        return dlls[0], dlls[0].stem
    candidate, dll = max(
        matches, key=lambda match: (len(match[0]), -len(match[1].stem))
    )
    return dll, candidate
