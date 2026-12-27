"""Finding and applying mod updates.

An update is discovered by asking the Forge about the installed versions and is
applied by replacing the files the mod owns, keeping a snapshot beforehand. Mods
the Forge does not know, or that no longer fit the SPT version, are reported
rather than touched.
"""

import tempfile
from collections.abc import Collection, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from pathlib import Path

from sptmod.core.archive import (
    extract,
    find_anchor,
)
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
    CatalogUnavailableError,
    ConflictError,
    DependencyError,
)
from sptmod.core.forge.catalog import download_of
from sptmod.core.forge.client import ForgeClient, UpdatesResult
from sptmod.core.forge.download import download_key, dropping_unusable_download
from sptmod.core.forge.matching import are_halves
from sptmod.core.forge.models import UpToDateMod
from sptmod.core.game_dir import (
    GameLayout,
    detect_layout,
    resolve_spt_version,
)
from sptmod.core.models import (
    ACTIVE_STATES,
    TRAILER_MOD_PREVIOUS_VERSION,
    Conflict,
    ModFile,
    ModInfo,
    ModState,
    ModType,
    Progress,
)
from sptmod.core.modmeta import (
    ModMeta,
    build_trailers,
    version_key,
)
from sptmod.core.ownership import SNAPSHOT_PREFIX, Ledger, handover_trailers, present_ledger
from sptmod.core.records import Tree, TreeChanges
from sptmod.core.repo import Repo
from sptmod.core.services.common import (
    DEPENDENCY_KINDS,
    InstallStep,
    blocked_message,
    for_game_layout,
    layout_sources,
    mods_in,
    open_catalog,
    owning_mod_dir,
    prefixed_progress,
    report_step,
    required_spt_version,
    resolve_active_mod,
    unlinked_mods,
)
from sptmod.core.services.install_archive import (
    read_meta,
)
from sptmod.core.services.install_forge import (
    download_entry,
)
from sptmod.core.services.removal import plan_removal, secure_unmanaged
from sptmod.core.services.state import (
    check_installable,
    ensure_installable,
    list_mods,
    read_history,
)
from sptmod.core.services.update_files import FileUpdate, agreed_files, plan_file_update
from sptmod.core.workspace import (
    game_lock,
    staging_dir,
)

# The public surface of this module: the service functions behind the CLI and
# the RPC adapter, their result types, and the constants consumers read.

@dataclass(frozen=True)
class UpdateCandidate:
    """An installed mod Forge recommends a newer version for.

    ``name`` is the name of the installed mod, ``link`` the download URL of the
    recommended version and empty when Forge published none.
    """

    name: str
    installed_version: str
    new_version: str
    version_id: int
    link: str = ""
    content_length: int | None = None
    reason: str = ""


@dataclass(frozen=True)
class BlockedUpdate:
    """An installed mod whose newer version other installed mods block.

    ``blocking_mods`` names the installed mods whose dependency constraints
    stand in the way.
    """

    name: str
    installed_version: str
    new_version: str
    reason: str = ""
    blocking_mods: list[str] = field(default_factory=list[str])


@dataclass(frozen=True)
class IncompatibleMod:
    """An installed mod without any version for the queried SPT release.

    ``latest_compatible_version`` is the newest version Forge has for any other
    SPT release, empty when Forge names none.
    """

    name: str
    installed_version: str
    reason: str = ""
    latest_compatible_version: str = ""


@dataclass(frozen=True)
class UpdatesReport:
    """What :func:`check_updates` found for the installed mods.

    ``skipped`` names the active mods that were not queried at all because
    they carry no Forge ID.
    """

    spt_version: str
    available: list[UpdateCandidate] = field(default_factory=list[UpdateCandidate])
    blocked: list[BlockedUpdate] = field(default_factory=list[BlockedUpdate])
    up_to_date: list[str] = field(default_factory=list[str])
    incompatible: list[IncompatibleMod] = field(default_factory=list[IncompatibleMod])
    skipped: list[str] = field(default_factory=list[str])


@dataclass(frozen=True)
class UpdateResult:
    """Outcome of :func:`update_mod`.

    A no-op leaves ``version``, ``commit`` and ``files`` empty and explains
    itself in ``notice``; ``previous_version`` then holds the installed
    version. ``files`` are the files of the update commit with their change,
    so the files the new version dropped appear as deletions. Where the server
    and the client half of the mod were updated together they are the ones of
    both.
    """

    name: str
    previous_version: str
    version: str = ""
    commit: str = ""
    files: list[ModFile] = field(default_factory=list[ModFile])
    warnings: list[Conflict] = field(default_factory=list[Conflict])
    notice: str = ""


def check_updates(
    path: Path,
    names: Sequence[str] | None = None,
    *,
    db_path: Path | None = None,
    client: ForgeClient | None = None,
) -> UpdatesReport:
    """Ask Forge which of the mods installed in ``path`` have newer versions.

    Queries ``/mods/updates`` with one ``identifier:version`` pair per active
    mod, identified by its ``Mod-Forge-Id``. Active mods without one are
    reported as ``skipped`` instead of being queried, also when a Forge mod has
    the same name: that may be a fork of the player's own. ``names`` restricts
    the report to those mods, matched case-insensitively; the query still covers
    all of them, because any active mod can block an update.

    The Forge leaves out a version it never published under exactly that name,
    which is what an adopted mod often has. It is then asked a second time with
    the closest version the cached mod list knows; the report still names the
    installed one. The server and the client half of one mod are asked about
    once, with the older of their versions.

    The report keeps the four answers of the endpoint apart, so a caller can
    show blocked updates and mods without a version for the installed SPT
    release next to the updates that can actually be applied. Nothing is
    downloaded or written.

    Args:
        path: The tracked game directory.
        names: The mods to check; without it every active mod.
        db_path: Catalog database path; defaults to :func:`default_db_path`.
            Without a usable catalog the Forge is asked only once.
        client: Forge API client; a default one is built when omitted.

    Returns:
        The available, blocked, up-to-date, incompatible and skipped mods.

    Raises:
        NotAGameDirError: the SPT version of ``path`` cannot be determined.
        ModNotFoundError: a name in ``names`` matches no active mod.
        AmbiguousModError: a name in ``names`` matches several mods.
        ForgeUnavailableError: the Forge API is unreachable.
        ForgeApiError: the Forge API answered with an error envelope.
        GitError: git failed.
    """
    if client is not None:
        return _query_updates(path, names, client, db_path)
    with ForgeClient() as owned:
        return _query_updates(path, names, owned, db_path)


def update_mod(
    path: Path,
    name: str,
    force: bool = False,
    progress: Progress | None = None,
    *,
    db_path: Path | None = None,
    client: ForgeClient | None = None,
) -> UpdateResult:
    """Update the active mod ``name`` in ``path`` to the recommended version.

    Takes the update :func:`check_updates` reports for the mod, downloads its
    archive and replaces the installed state in a single commit
    ``mod: <name> <old> → <new>``: the files of the old version the new one no
    longer provides are deleted, the new files are copied in, and the commit
    carries the full trailer set with ``Mod-State: updated``,
    ``Mod-Previous-Version`` set to the old version, ``Mod-Source`` set to the
    download URL and the Forge IDs of the new version. Files below
    ``BepInEx/config/`` are never touched, and a settings file inside the mod
    that was edited since the mod brought it keeps its content, also where the
    new version keeps it at another place. Warnings name the edited files the new
    version ships other defaults for, moved or does not have any more.

    Where the server and the client half of the mod are managed as two mods with
    the same link, both are updated together, each in its own commit with its
    own name and its own part of the files. A disabled half stays as it is.

    A mod Forge reports no applicable update for is left untouched and reported
    as a no-op through ``notice``, which also covers a blocked update and a mod
    without a version for the installed SPT release.

    Args:
        path: The tracked game directory.
        name: The mod to update, matched case-insensitively.
        force: Update despite conflicts, missing dependencies or an
            incompatible SPT version, but never over files of a mod that is
            not linked to the Forge.
        progress: Optional callback for download and install progress.
        db_path: Catalog database path; defaults to :func:`default_db_path`.
            Without a usable catalog the Forge is asked only once.
        client: Forge API client; a default one is built when omitted.

    Returns:
        The old and new version with the commit and its files, or a no-op
        result carrying a notice.

    Raises:
        NotAGameDirError: ``path`` is no SPT game directory or its SPT version
            cannot be determined.
        ModNotFoundError: no active mod matches ``name``, or it was disabled or
            removed while the new version was downloaded.
        AmbiguousModError: several mods match ``name``.
        ArchiveError: the update has no download link, or its archive is
            incomplete, unreadable or unsafe.
        DirtyTreeError: the working tree has uncommitted or untracked changes.
        GameRunningError: the SPT server or client is running.
        ConflictError: a file or DLL conflict blocks the update and ``force``
            is not set, a mod that is not linked to the Forge would be
            replaced, or the link of the mod changed while the new version was
            downloaded.
        DependencyError: a dependency check blocks the update and ``force`` is
            not set.
        ModFileWriteError: a file of the new version could not be written
            into the game directory; the previous version is in place.
        ForgeUnavailableError: the Forge API or the download URL is
            unreachable.
        ForgeApiError: the Forge API answered with an error envelope.
        GitError: git failed.
    """
    if client is not None:
        return _apply_update(path, name, force, progress, client, db_path)
    with ForgeClient() as owned:
        return _apply_update(path, name, force, progress, owned, db_path)


def _query_updates(
    path: Path,
    names: Sequence[str] | None,
    client: ForgeClient,
    db_path: Path | None,
) -> UpdatesReport:
    version = required_spt_version(path)
    tracked = list_mods(path, include_all=True)
    active = [mod for mod in tracked if mod.state in ACTIVE_STATES]
    named = active if names is None else [resolve_active_mod(tracked, name) for name in names]
    wanted = {mod.name for mod in named}
    # Should two mods share a Forge ID without being halves of one mod, the
    # answer is about the one asked for.
    active.sort(key=lambda mod: mod.name in wanted)

    identified: dict[str, list[ModInfo]] = {}
    for mod in active:
        if mod.forge_id:
            known = identified.get(mod.forge_id, [])
            identified[mod.forge_id] = [*known, mod] if known and are_halves(known[-1], mod) else [mod]

    skipped = [mod.name for mod in active if not mod.forge_id and mod.name in wanted]
    if wanted <= set(skipped):
        return UpdatesReport(spt_version=version, skipped=skipped)
    asked = {forge_id: _oldest_version(mods) for forge_id, mods in identified.items()}
    result = client.updates(list(asked.items()), version)
    answered = _answered(result)
    stand_ins = _stand_ins({key: asked[key] for key in asked if key not in answered}, db_path)
    if stand_ins:
        result = client.updates(list((asked | stand_ins).items()), version)
    reported = {forge_id: [mod for mod in mods if mod.name in wanted] for forge_id, mods in identified.items()}
    return replace(_updates_report(result, reported, client, db_path), skipped=skipped)


def _oldest_version(mods: Sequence[ModInfo]) -> str:
    """Return the lowest version of ``mods``, ones that cannot be compared last."""
    keys = {mod.version: version_key(mod.version) for mod in mods}
    return min(keys, key=lambda version: (keys[version] is None, keys[version] or ()))


def _answered(result: UpdatesResult) -> set[str]:
    """Return the Forge IDs ``result`` says anything about."""
    return {
        *(str(update.current_version.mod_id) for update in result.updates),
        *(str(blocked.current_version.mod_id) for blocked in result.blocked_updates),
        *(str(mod.mod_id) for mod in result.up_to_date),
        *(str(mod.mod_id) for mod in result.incompatible_with_spt),
    }


def _stand_ins(left_out: Mapping[str, str], db_path: Path | None) -> dict[str, str]:
    """Return the published version to ask about in place of each version in ``left_out``.

    That is the highest cached one not newer than it, or the lowest one there
    is. A mod without one, or whose version cannot be compared, is left out.
    """
    stand_ins: dict[str, str] = {}
    if not left_out:
        return stand_ins
    with suppress(CatalogUnavailableError), open_catalog(db_path) as catalog:
        for forge_id, installed in left_out.items():
            wanted = version_key(installed)
            published = {
                key: known.version
                for known in (catalog.get_versions(int(forge_id)) if forge_id.isdecimal() else [])
                if (key := version_key(known.version)) is not None
            }
            if wanted is None or not published:
                continue
            closest = max((key for key in published if key <= wanted), default=min(published))
            if published[closest] != installed:
                stand_ins[forge_id] = published[closest]
    return stand_ins


def _updates_report(
    result: UpdatesResult, reported: Mapping[str, Sequence[ModInfo]], client: ForgeClient, db_path: Path | None
) -> UpdatesReport:
    """Sort the four lists of the updates endpoint into an ``UpdatesReport``.

    Every entry is named after the installed mods of ``reported`` its Forge ID
    belongs to, so the report speaks about the mods the game directory knows,
    in the versions they have there. A mod the Forge was asked about in another
    version can have the new one already, or be behind the one asked about,
    which then is its update.
    """
    report = UpdatesReport(spt_version=result.spt_version)
    for update in result.updates:
        new = update.recommended_version
        for mod in reported.get(str(update.current_version.mod_id), ()):
            if _has_already(mod, update.current_version.version, new.version):
                report.up_to_date.append(mod.name)
                continue
            report.available.append(
                UpdateCandidate(
                    name=mod.name,
                    installed_version=mod.version,
                    new_version=new.version,
                    version_id=new.id,
                    link=new.link or "",
                    content_length=new.content_length,
                    reason=update.update_reason,
                )
            )
    for blocked in result.blocked_updates:
        for mod in reported.get(str(blocked.current_version.mod_id), ()):
            if _has_already(mod, blocked.current_version.version, blocked.latest_version.version):
                report.up_to_date.append(mod.name)
                continue
            report.blocked.append(
                BlockedUpdate(
                    name=mod.name,
                    installed_version=mod.version,
                    new_version=blocked.latest_version.version,
                    reason=blocked.block_reason,
                    blocking_mods=[blocker.mod_name for blocker in blocked.blocking_mods],
                )
            )
    for current in result.up_to_date:
        for mod in reported.get(str(current.mod_id), ()):
            if _is_older(mod.version, current.version, unknown=False):
                link, content_length = _published_download(current, client, db_path, result.spt_version)
                report.available.append(
                    UpdateCandidate(
                        name=mod.name,
                        installed_version=mod.version,
                        new_version=current.version,
                        version_id=current.id,
                        link=link,
                        content_length=content_length,
                    )
                )
            else:
                report.up_to_date.append(mod.name)
    for unfit in result.incompatible_with_spt:
        report.incompatible.extend(
            IncompatibleMod(
                name=mod.name,
                installed_version=mod.version,
                reason=unfit.reason,
                latest_compatible_version=unfit.latest_compatible_version or "",
            )
            for mod in reported.get(str(unfit.mod_id), ())
        )
    return report


def _published_download(
    current: UpToDateMod, client: ForgeClient, db_path: Path | None, spt_version: str
) -> tuple[str, int | None]:
    """Return the link and the size of the version ``current`` is about, for ``spt_version``."""
    with open_catalog(db_path) as catalog:
        versions = catalog.fetch_versions(client, current.mod_id)
    link, content_length = next(
        (download_of(known, spt_version) for known in versions if known.id == current.id), None
    ) or (None, None)
    return link or "", content_length


def _has_already(mod: ModInfo, asked: str, new: str) -> bool:
    """Return whether ``mod``, asked about as ``asked``, is not older than ``new``."""
    return asked != mod.version and not _is_older(mod.version, new, unknown=True)


def _is_older(version: str, other: str, *, unknown: bool) -> bool:
    """Return whether ``version`` is older than ``other``, ``unknown`` when they cannot be compared."""
    key, other_key = version_key(version), version_key(other)
    return unknown if key is None or other_key is None else key < other_key


def _apply_update(
    path: Path,
    name: str,
    force: bool,
    progress: Progress | None,
    client: ForgeClient,
    db_path: Path | None,
) -> UpdateResult:
    game_layout = detect_layout(path)
    repo = Repo(path)
    mod = resolve_active_mod(mods_in(read_history(repo)), name)
    forge_id = mod.forge_id
    check_installable(repo)

    report = _query_updates(path, [mod.name], client, db_path)
    candidate = next(
        (entry for entry in report.available if entry.name == mod.name), None
    )
    if candidate is None:
        return UpdateResult(
            name=mod.name,
            previous_version=mod.version,
            notice=_no_update_notice(mod, report),
        )

    reporter = prefixed_progress(progress, f"{mod.name} {candidate.new_version}")

    with tempfile.TemporaryDirectory(prefix="sptmod-", dir=staging_dir()) as temp_name:
        report_step(reporter, InstallStep.CHECK, "downloading the new version")
        key = download_key(candidate.version_id, candidate.new_version, candidate.link)
        archive = download_entry(
            client,
            candidate.link,
            candidate.content_length,
            key,
            mod.name,
            reporter,
        )
        unpacked = Path(temp_name, "unpacked")
        unpacked.mkdir()
        with dropping_unusable_download(key):
            report_step(reporter, InstallStep.EXTRACT, f"extracting {archive.name}")
            extract(archive, unpacked)

            report_step(reporter, InstallStep.ANCHOR, "searching the mod anchor")
            layout = for_game_layout(
                find_anchor(unpacked, has_server_patchers=game_layout.is_il2cpp), game_layout
            )

        report_step(reporter, InstallStep.METADATA, "reading the mod metadata")
        meta = read_meta(
            layout, game_layout.mods_dir, mod.name, candidate.new_version, archive
        )

        with game_lock(path, f"updating {mod.name}", reporter):
            ledger = present_ledger(repo, game_layout, ensure_installable(repo))
            mods = mods_in(ledger.commits)
            mod = resolve_active_mod([known for known in mods if known.name == mod.name], mod.name)
            if mod.forge_id != forge_id:
                raise ConflictError(
                    f"{mod.name} is not linked to the same Forge mod any more as when the "
                    f"update started, so nothing was changed. Look for updates again."
                )

            report_step(
                reporter, InstallStep.CONFLICTS, "checking conflicts and dependencies"
            )
            parts = _parts(mods, mod, layout.mod_type, record_files(repo, layout_sources(layout)), game_layout)
            arriving = {file: entry for part in parts for file, entry in part.files.items()}
            absorbed = _absorbed_entries(ledger, game_layout, mods, arriving)
            warnings = _check_update_conflicts(
                repo,
                ledger,
                {file: source for file, source in layout_sources(layout).items() if file in arriving},
                meta,
                [*parts, *absorbed],
                force,
            )
            planned = _plan_parts(repo, game_layout, ledger, parts, absorbed, candidate, meta)
            warnings.extend(planned.warnings)
            warnings.extend(report_settings_left_out(layout.settings))
            report_step(
                reporter, InstallStep.COPY, f"copying {len(arriving)} files"
            )
            report_step(
                reporter,
                InstallStep.COMMIT,
                f"committing {mod.name} {candidate.new_version}",
            )
            commits = apply_change(
                repo, f"updating {mod.name}", planned.steps, discard=planned.discard, present=ledger
            )

    report_step(
        reporter,
        InstallStep.COMMIT,
        f"updated {mod.name} to {candidate.new_version}",
        percent=100,
    )
    return UpdateResult(
        name=mod.name,
        previous_version=mod.version,
        version=candidate.new_version,
        commit=commits[planned.own_steps[0]],
        files=[file for position in planned.own_steps for file in repo.show_files(commits[position])],
        warnings=warnings,
    )


@dataclass(frozen=True)
class _Part:
    """What one managed mod gets from the new version; ``mod`` has the type it has then."""

    mod: ModInfo
    files: Tree


def _parts(
    mods: Sequence[ModInfo], mod: ModInfo, shipped_type: ModType, shipped: Tree, layout: GameLayout
) -> list[_Part]:
    """Share the files ``shipped`` between ``mod``, which comes first, and the other half of it.

    The server half gets what is below the folders of server mods and the client
    half the rest. A disabled half gets nothing, and its files are left out.
    """
    others = [
        known
        for known in mods
        if known.state != ModState.REMOVED and known.forge_id == mod.forge_id and are_halves(mod, known)
    ]
    if not others:
        return [_Part(replace(mod, mod_type=shipped_type), shipped)]
    return [
        _Part(
            half,
            {
                file: entry
                for file, entry in shipped.items()
                if any(map(file.is_relative_to, layout.server_mod_dirs)) == (half.mod_type == ModType.SERVER)
            },
        )
        for half in (mod, others[0])
        if half.state in ACTIVE_STATES
    ]


def _absorbed_entries(
    ledger: Ledger, layout: GameLayout, mods: Sequence[ModInfo], arriving: Collection[Path]
) -> list[_Part]:
    """Return the entries a new version shipping ``arriving`` makes part of the updated mod.

    A prepatcher put there by hand was adopted on its own, although it belongs
    to a server mod. Its entry has nothing but that folder, and no other mod
    came with any of its files.
    """
    folders = {owning_mod_dir(file, layout) for file in arriving}
    return [
        _Part(mod, {})
        for mod in mods
        if mod.state in ACTIVE_STATES
        and not mod.forge_id
        and (place := Path(mod.source)) in folders
        and place.parent in layout.server_mod_dirs[1:]
        and not ledger.covered(mod.name)
        and all(file.is_relative_to(place) for file in ledger.owned(mod.name))
    ]


@dataclass(frozen=True)
class _Plan:
    """The steps of an update; ``own_steps`` are the positions of the ones updating a mod.

    ``discard`` are files nobody recorded that the update replaces.
    """

    steps: list[Step]
    own_steps: list[int]
    warnings: list[Conflict]
    discard: list[Path]


def _plan_parts(
    repo: Repo,
    layout: GameLayout,
    ledger: Ledger,
    parts: Sequence[_Part],
    absorbed: Sequence[_Part],
    candidate: UpdateCandidate,
    meta: ModMeta,
) -> _Plan:
    """Plan the update of every mod in ``parts``, after removing the ``absorbed`` ones and securing what is there."""
    arriving = [file for part in parts for file in part.files]
    plan = _Plan(steps=[], own_steps=[], warnings=[], discard=[])
    for entry in absorbed:
        removal = plan_removal(repo, layout, ledger, entry.mod, ModState.REMOVED, arriving)
        plan.steps.extend(removal.steps)
        plan.discard.extend(removal.kept)
        new = {file: content for part in parts for file, content in part.files.items()}
        replaced = [file.name for file in ledger.owned(entry.mod.name) if ledger.tree.get(file) != new.get(file)]
        changed = f". The new version replaced {', '.join(replaced)}, with any changes of yours" if replaced else ""
        plan.warnings.append(
            Conflict(
                kind="tracked-file",
                severity="warning",
                message=(
                    f"{parts[0].mod.name} now comes with {entry.mod.source} itself, so the mod "
                    f"{entry.mod.name} you had adopted from there is part of it and not listed any more"
                    f"{changed}"
                ),
                path=Path(entry.mod.source),
                mod=entry.mod.name,
            )
        )
    secured = secure_unmanaged(repo, layout, ledger, parts[0].mod.name, arriving, plan.discard)
    plan.steps.extend([secured] if secured else [])
    leaving = {file: content for step in plan.steps for file, content in step.changes.items()}
    gone = {entry.mod.name for entry in absorbed}
    active = {mod.name for mod in mods_in(ledger.commits) if mod.state in ACTIVE_STATES} - gone
    for part in parts:
        files = plan_file_update(ledger, layout, part.mod.name, part.files, active - {part.mod.name})
        plan.warnings.extend(files.warnings)
        plan.own_steps.append(len(plan.steps))
        plan.steps.extend(_update_steps(ledger, part.mod, files, candidate, meta, leaving))
    return plan


def _update_steps(
    ledger: Ledger, mod: ModInfo, files: FileUpdate, candidate: UpdateCandidate, meta: ModMeta, leaving: TreeChanges
) -> list[Step]:
    """Return the step updating ``mod``, followed by the one carrying its settings over, if any."""
    draft = replace(
        mod,
        version=candidate.new_version,
        author=meta.author,
        spt_range=meta.spt_range,
        state=ModState.UPDATED,
        forge_version_id=str(candidate.version_id),
        guid=meta.guid,
        source=candidate.link,
    )
    steps = [
        Step(
            message=f"mod: {mod.name} {mod.version} → {candidate.new_version}",
            trailers={
                **build_trailers(draft),
                TRAILER_MOD_PREVIOUS_VERSION: mod.version,
                **handover_trailers(
                    ledger,
                    mod.name,
                    files.changes,
                    leaving=leaving,
                    dropped=files.dropped,
                ),
            },
            changes=files.changes,
        )
    ]
    if files.carried:
        # On their own, so the new defaults stay known as such.
        steps.append(Step(message=f"{SNAPSHOT_PREFIX}settings of {mod.name} carried over", changes=files.carried))
    return steps


def _check_update_conflicts(
    repo: Repo,
    ledger: Ledger,
    sources: Mapping[Path, Path],
    meta: ModMeta,
    parts: Sequence[_Part],
    force: bool,
) -> list[Conflict]:
    """Run the install checks of an update, ignoring the mod's own files.

    The new version overwrites the files of the old one by design, so file
    conflicts with the mod being updated, or with the other half of it, are not
    findings, and neither are the files a mod written over it has just the same.
    ``force`` does not count against a mod without a Forge ID.
    """
    arriving = list(sources)
    updated = {part.mod.name for part in parts}
    agreed = {file for part in parts for file in agreed_files(ledger, part.mod.name, part.files)}
    mods = mods_in(ledger.commits)
    active = [other for other in mods if other.state in ACTIVE_STATES and other.name not in updated]
    protected = unlinked_mods(mods)
    findings = apply_force(
        [
            *[
                finding
                for finding in check_file_conflicts(repo, arriving, ledger)
                if finding.mod not in updated and finding.path not in agreed
            ],
            *check_disabled_files(repo, arriving, mods, ledger),
            *check_dll_duplicates(repo.path, arriving),
            *check_dependencies(active, meta),
            *check_spt_compat(
                resolve_spt_version(detect_layout(repo.path), repo) or "", meta.spt_range
            ),
            *check_server_mods(repo, sources),
        ],
        force,
        protected,
    )
    blocking = [finding for finding in findings if finding.severity == "error"]
    files = [finding for finding in blocking if finding.kind not in DEPENDENCY_KINDS]
    if files:
        raise ConflictError(blocked_message(parts[0].mod.name, blocking, protected), findings)
    if blocking:
        raise DependencyError(blocked_message(parts[0].mod.name, blocking), findings)
    return findings


def _no_update_notice(mod: ModInfo, report: UpdatesReport) -> str:
    """Explain why an update of ``mod`` is a no-op."""
    if mod.name in report.skipped:
        return f"{mod.name} is not linked to a Forge mod, so there are no updates for it."
    blocked = next((entry for entry in report.blocked if entry.name == mod.name), None)
    if blocked is not None:
        blockers = ", ".join(blocked.blocking_mods)
        return (
            f"{mod.name} {mod.version} cannot be updated to "
            f"{blocked.new_version}: {blocked.reason}"
            + (f" (blocked by {blockers})" if blockers else "")
        )
    incompatible = next(
        (entry for entry in report.incompatible if entry.name == mod.name), None
    )
    if incompatible is not None:
        return (
            f"{mod.name} {mod.version} has no version for SPT "
            f"{report.spt_version}: {incompatible.reason}"
        )
    if mod.name in report.up_to_date:
        return f"{mod.name} {mod.version} is up to date"
    return f"Forge reports no update for {mod.name} {mod.version}"
