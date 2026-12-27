"""Creating a complete new SPT installation from the player's own game.

The game is only read. Everything is built below ``sptmod-unfinished`` in the
chosen folder (:mod:`sptmod.core.installation.unfinished`), so a creation that
was stopped at any point goes on when it is called again with the same folder.
"""

import os
import shutil
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Final, Literal

from sptmod.core import durable
from sptmod.core.errors import (
    AlreadyInitializedError,
    ClientBuildMismatchError,
    GitMissingError,
    InstallationFailedError,
    InstallationTargetError,
    LiveClientError,
    SptmodError,
    SptReleaseUnavailableError,
)
from sptmod.core.game_dir import ensure_game_not_running
from sptmod.core.installation.copying import (
    CopyPlan,
    copy_client,
    plain_reason,
    plan_copy,
    refuse_overlap,
    shares_data,
)
from sptmod.core.installation.live_client import (
    CONSISTENCY_FILE_NAME,
    LiveClient,
    check_files,
    find_live_clients,
    read_consistency,
    read_live_client,
)
from sptmod.core.installation.patches import PatchDocument
from sptmod.core.installation.patching import PATCH, apply_step, space_to_patch
from sptmod.core.installation.release import RESERVED_NAMES, unpack_release
from sptmod.core.installation.route import (
    PATCH_DOWNLOAD,
    download_patches,
    drop_downloads,
    is_withdrawn,
    keep_documents,
    missing_size,
    published_route,
    read_documents,
)
from sptmod.core.installation.unfinished import InstallationState, Unfinished
from sptmod.core.models import Progress
from sptmod.core.repo import ensure_git_available
from sptmod.core.services.gamedir import set_up_game_dir
from sptmod.core.sptrelease.apply import compare_versions, version_key
from sptmod.core.sptrelease.client import UNKNOWN_DATE, SptRelease
from sptmod.core.sptrelease.download import download_release
from sptmod.core.sptrelease.listing import installable_releases
from sptmod.core.whitelist import RUNTIME_DIR_NAMES
from sptmod.core.workspace import download_cache_dir

type InstallationVerdict = Literal["fits", "newer", "too_old"]

CHECK: Final = "check"
COPY: Final = "copy"
DOWNLOAD: Final = "download"
EXTRACT: Final = "extract"
SETUP: Final = "setup"

# Releases before this one use a folder layout sptmod does not support.
_OLDEST_SUPPORTED: Final = "4.0.0"
# SPT 5.0 unpacks to 1.97 times its download.
_UNPACKED_PER_DOWNLOADED: Final = 2
# Taken for a release whose size the source does not say; SPT 5.0 has 0.7 GB.
_USUAL_DOWNLOAD_BYTES: Final = 1000**3
# A patch from build 49581 to 48982 rewrites 36 of 85 GB.
_REWRITTEN_SHARE: Final = 2
_LINUX_PROGRAMS: Final = "*.Linux"


@dataclass(frozen=True)
class InstallableRelease:
    """A published SPT release a new installation can be made with.

    ``client_build`` is the build of the game it needs; ``download_size`` is in
    bytes and None when the source does not say.
    """

    spt_version: str
    client_build: int
    download_size: int | None = None


@dataclass(frozen=True)
class PlannedStep:
    """One step of creating a new installation.

    ``name`` is the step the progress reports carry, ``title`` what the player
    reads, and ``size`` is in bytes, zero when there is nothing to say.
    """

    name: str
    title: str
    size: int = 0


@dataclass(frozen=True)
class NewInstallationPlan:
    """What creating a new installation would do, and whether it can start.

    ``verdict`` compares the game with what the release needs and ``message``
    says it in a sentence. ``steps`` are the ones still to do, in order.
    ``copy_size`` is what is left to copy, ``download_size`` what is left to
    download, patches included, estimated when the source does not say.
    ``needed_space`` is an estimate: the copy unless it shares its data, what
    turning a newer game back takes, twice the unpacked release (taken as
    twice its download), and the download when it is kept on the same disk.
    ``continues`` says that the folder holds an unfinished installation of the
    same game and version. ``problem`` says why while ``ready`` is false.
    ``warnings`` are sentences about the game the player can accept.
    """

    source: LiveClient
    target: Path | None
    spt_version: str
    client_build: int
    verdict: InstallationVerdict
    message: str
    steps: list[PlannedStep] = field(default_factory=list[PlannedStep])
    copy_size: int = 0
    shares_data: bool = False
    download_size: int = 0
    needed_space: int = 0
    free_space: int = 0
    continues: bool = False
    ready: bool = False
    problem: str = ""
    warnings: list[str] = field(default_factory=list[str])


@dataclass(frozen=True)
class NewInstallationResult:
    """The finished installation."""

    game_dir: Path
    spt_version: str
    client_build: int
    warnings: list[str] = field(default_factory=list[str])


@dataclass(frozen=True)
class CancelResult:
    """What asking a running creation to stop came to."""

    message: str


def list_installable_releases() -> list[InstallableRelease]:
    """Return the SPT releases a new installation can be made with, the highest version first.

    The source is asked every time; while it cannot be read, the listing
    stored earlier answers.

    Raises:
        SptReleaseUnavailableError: the source cannot be read and nothing is
            stored.
    """
    return [
        InstallableRelease(release.version, int(release.client_build), release.content_length)
        for release in _offered(refresh=True)
    ]


def plan_new_installation(
    source: Path, target: Path | None = None, spt_version: str | None = None
) -> NewInstallationPlan:
    """Describe what creating a new installation would do, changing nothing.

    Args:
        source: The player's own game.
        target: The folder for the new installation; without it only the game
            is judged and the plan is never ready.
        spt_version: The SPT version; the newest one when omitted.

    Raises:
        LiveClientError: ``source`` holds no game that can be copied.
        InstallationTargetError: ``target`` cannot be used.
        SptReleaseUnavailableError: the releases cannot be read, or none has
            that version.
    """
    return _prepare(source, target, spt_version).plan


def create_new_installation(
    source: Path, target: Path, spt_version: str, progress: Progress | None = None
) -> NewInstallationResult:
    """Create a complete SPT installation in ``target``, or continue doing so.

    ``progress`` names the current step of the plan; its percentage counts
    within that step. An error or the end of the process leaves an unfinished
    installation, which the same call completes.

    Raises:
        LiveClientError: ``source`` holds no game that can be copied.
        InstallationTargetError: ``target`` cannot be used, is too small, or
            holds an unfinished installation of another game or version.
        ClientBuildMismatchError: the game is older than SPT needs, or newer
            and SPT has not published how to turn it back.
        InstallationCancelledError: the player stopped it.
        InstallationFailedError: the system refused a change.
        GameRunningError: the game or the SPT server is running.
        OperationInProgressError: another call works in that folder.
        SptReleaseUnavailableError: that version is not offered, or the list
            of patches cannot be read.
        ForgeUnavailableError: a download cannot be reached.
        ArchiveError: a download is not what SPT published.
        ConflictError: somebody else keeps a history in the folder.
        GitMissingError: a program sptmod needs is not installed.
    """
    place = _absolute(target)
    refuse_overlap(_absolute(source), place)
    unfinished = Unfinished(place)
    try:
        # Held from the very beginning, so a request to stop counts while planning too.
        with unfinished.hold():
            try:
                return _create(source, place, spt_version, unfinished, progress)
            except (SptmodError, OSError):
                # Who asked to stop does not care what failed meanwhile.
                unfinished.check()
                raise
    except OSError as error:
        raise InstallationFailedError(
            f"The new installation in {place} cannot go on: {plain_reason(error)}. "
            f"You can continue it by choosing the same folder again."
        ) from error


def cancel_new_installation(target: Path) -> CancelResult:
    """Ask the creation working in ``target`` to stop; what is done stays.

    The creation itself then ends with ``InstallationCancelledError``.

    Raises:
        InstallationTargetError: no unfinished installation is there.
        InstallationFailedError: the request could not be written.
    """
    place = _absolute(target)
    Unfinished(place).request_cancel()
    return CancelResult(
        f"The new installation in {place} stops as soon as the current file is done. "
        f"Choose the same folder again to continue it."
    )


def _create(
    source: Path, target: Path, spt_version: str, unfinished: Unfinished, progress: Progress | None
) -> NewInstallationResult:
    """Plan the installation in ``target``, which is held, and carry it out."""
    ensure_game_not_running()
    prepared = _prepare(source, target, spt_version)
    plan = prepared.plan
    if prepared.refusal is not None:
        raise prepared.refusal
    ensure_git_available()
    if not plan.ready:
        raise InstallationTargetError(plan.problem)
    warnings = _Creation(target, unfinished, prepared, progress).run()
    return NewInstallationResult(target, plan.spt_version, plan.client_build, [*plan.warnings, *warnings])


@dataclass(frozen=True)
class _Prepared:
    """A plan with what carrying it out needs besides.

    ``documents`` are those of the patches still to apply, and ``refusal`` is
    why this game cannot be used at all.
    """

    plan: NewInstallationPlan
    release: SptRelease
    state: InstallationState
    copy: CopyPlan
    documents: tuple[PatchDocument, ...] = ()
    refusal: SptmodError | None = None


@dataclass(frozen=True)
class _Way:
    """How a copy of the game gets to the build a release needs.

    ``state`` names the patches, ``documents`` say what those still to apply
    do, and ``refusal`` why there is no way.
    """

    state: InstallationState
    documents: tuple[PatchDocument, ...] = ()
    refusal: SptmodError | None = None


@dataclass(frozen=True)
class _Creation:
    """One call working on the installation in ``target``, which it holds."""

    target: Path
    unfinished: Unfinished
    prepared: _Prepared
    progress: Progress | None

    def run(self) -> list[str]:
        """Do every step that is left and return what the player should know."""
        self._report(CHECK, 0, "Checking the game and the folder")
        state = self.prepared.state
        self.unfinished.write(state)
        if self.prepared.documents:
            keep_documents(state.route, self.unfinished.patches)
        if COPY not in state.done:
            self._copy()
            state = replace(state, done=(*state.done, COPY))
            self.unfinished.write(state)
        if EXTRACT not in state.done:
            if state.route:
                state = self._turn_back(state)
            self._add_release()
            state = replace(state, done=(*state.done, EXTRACT))
            self.unfinished.write(state)
        self.unfinished.check()
        return self._set_up()

    def _copy(self) -> None:
        _drop_others(self.unfinished.client, self.prepared.copy.files)
        copy_client(self.prepared.copy, self.unfinished.client, self.progress, self.unfinished.check)

    def _turn_back(self, state: InstallationState) -> InstallationState:
        """Apply the patches that are left and return the state after them."""
        client, folder, documents = self.unfinished.client, self.unfinished.patches, self.prepared.documents
        # An earlier call may have ended before it could remove them.
        drop_downloads(state.route, documents, folder)
        if documents:
            self._report(PATCH_DOWNLOAD, 0, "Downloading the patches")
            download_patches(state.route[state.patched :], documents, folder, self._report)
            self._require_space_to_patch(state)
        for number, document in enumerate(documents, 1):
            report = partial(self._report_patch, state.patched, len(state.route))
            apply_step(client, document, folder.joinpath, folder, report, self.unfinished.check)
            state = replace(state, patched=state.patched + 1)
            self.unfinished.write(state)
            drop_downloads(state.route, documents[number:], folder)
        consistency = read_consistency(client)
        if consistency is None or consistency.build != state.client_build:
            raise InstallationFailedError(
                f"The copy of the game in {self.target} is not the version SPT needs. "
                f"Create the new installation again in an empty folder."
            )
        return state

    def _require_space_to_patch(self, state: InstallationState) -> None:
        """Look at the space again now that the patches say what they rewrite."""
        disk_size, free = _disk_of(self.target)
        needed = _space_to_patch(self.unfinished, state, self.prepared.documents, self.prepared.plan.shares_data)
        problem = _shortage(self.target, needed + _space_for_release(self.prepared.release, disk_size), free)
        if problem:
            raise InstallationTargetError(problem)

    def _report_patch(self, applied: int, count: int, step: str, percent: int, message: str) -> None:
        """Report one patch as its part of all of them."""
        which = f" (patch {applied + 1} of {count})" if count > 1 else ""
        self._report(step, (applied * 100 + percent) // count, f"{message}{which}")

    def _add_release(self) -> None:
        """Download the release, unpack it on its own and move its files into the copy."""
        release = self.prepared.release
        self._report(DOWNLOAD, 0, f"Downloading SPT {release.version}")
        archive = download_release(release, self._report_download)
        self._report(EXTRACT, 0, f"Unpacking SPT {release.version}")
        unpacked = self.unfinished.client.with_name("release")
        if unpacked.exists():
            shutil.rmtree(unpacked)
        unpacked.mkdir()
        try:
            unpack_release(release, archive, unpacked)
        except SptmodError:
            shutil.rmtree(unpacked, ignore_errors=True)
            raise
        for program in unpacked.rglob(_LINUX_PROGRAMS):
            program.chmod(program.stat().st_mode | 0o111)
        moved = list(_move_into(unpacked, self.unfinished.client, self.unfinished.check))
        shutil.rmtree(unpacked)
        durable.flush(self.unfinished.client, moved)

    def _set_up(self) -> list[str]:
        """Move the installation to its place and put it under the care of sptmod."""
        self._report(SETUP, 0, "Setting up the new installation")
        self.unfinished.publish(_runtime_name(self.unfinished.client, self.target))
        self.unfinished.begin_setup()
        warnings: list[str] = []
        # An earlier call may have come this far.
        with suppress(AlreadyInitializedError):
            warnings = set_up_game_dir(self.target, spt_version=self.prepared.plan.spt_version).warnings
        self.unfinished.finish()
        self._report(SETUP, 100, "The new installation is ready")
        return warnings

    def _report_download(self, step: str, percent: int, message: str) -> None:
        """Report the download and the check of what arrived as one step, or the plan would jump back."""
        del step
        self._report(DOWNLOAD, percent, message)

    def _report(self, step: str, percent: int, message: str) -> None:
        """Pass a report on, stopping here when the player asked for that."""
        if step != SETUP:
            self.unfinished.check()
        if self.progress is not None:
            self.progress(step=step, percent=percent, message=message)


def _prepare(source: Path, target: Path | None, spt_version: str | None) -> _Prepared:
    """Look at the game, the folder and the releases and put the plan together."""
    live = read_live_client(_absolute(source))
    place = None if target is None else _absolute(target)
    found = None
    if place is not None:
        refuse_overlap(live.path, place)
        Unfinished(place).ensure_usable()
        found = Unfinished(place).read()
    release = _release(spt_version, found)
    needed_build = int(release.client_build)
    state = InstallationState(os.path.realpath(live.path), live.build, release.version, needed_build, ())
    is_continued = found is not None and _is_same(found, state)
    if found is not None and is_continued:
        state = found
        # Until the copy is complete, it is made from the game as it is now.
        if COPY not in found.done and found.source_build != live.build:
            state = replace(found, source_build=live.build, route=(), patched=0)
    whole = copy = plan_copy(live.path, RESERVED_NAMES)
    kept = None if place is None else Unfinished(place).patches
    way = _find_way(state, live, kept)
    state = way.state
    if way.documents and COPY not in state.done:
        copy = plan_copy(live.path, [*RESERVED_NAMES, *way.documents[0].replaced])
    # Once the copy is complete, the game may have been updated since.
    verdict = _verdict(state.source_build, needed_build)
    patch_size = missing_size(way.documents, kept)
    plan = NewInstallationPlan(
        source=live,
        target=place,
        spt_version=release.version,
        client_build=needed_build,
        verdict=verdict,
        message=str(way.refusal or _message(verdict, state)),
        steps=_steps(way, copy.size, patch_size, release),
        copy_size=0 if COPY in state.done else copy.size,
        download_size=patch_size + (0 if EXTRACT in state.done else _download_size(release)),
        continues=is_continued,
        problem="Choose a folder for the new installation.",
        warnings=[] if COPY in state.done else check_files(whole, _originals(way.documents)),
    )
    if place is not None:
        plan = _with_space(plan, place, copy, way, release)
        if found is not None and not is_continued:
            plan = replace(plan, problem=_other_installation(place, found))
    try:
        ensure_git_available()
    except GitMissingError as error:
        plan = replace(plan, problem=str(error))
    if way.refusal is not None:
        plan = replace(plan, problem=plan.message)
    return _Prepared(replace(plan, ready=not plan.problem), release, state, copy, way.documents, way.refusal)


def _find_way(state: InstallationState, live: LiveClient, kept: Path | None) -> _Way:
    """Find out how a copy of ``live`` gets to the build the release needs.

    Patches chosen by an earlier call stay the chosen ones; ``kept`` is where
    they lie. Only when SPT withdrew them before all of it was downloaded, the
    copy is completed for the ones offered now.
    """
    if state.route and not state.patched and kept is not None and is_withdrawn(state.route, kept):
        state = replace(state, source_build=live.build, done=(), route=())
    verdict = _verdict(state.source_build, state.client_build)
    try:
        if verdict == "too_old":
            raise ClientBuildMismatchError("Update the game first with its launcher or Steam.")
        if verdict == "fits":
            return _Way(state)
        if COPY not in state.done and read_consistency(live.path) is None:
            raise LiveClientError(
                f"It cannot be turned back, because its list of files ({CONSISTENCY_FILE_NAME}) is missing or "
                f"damaged. Let the launcher of the game or Steam check the game files, then try again."
            )
        route = state.route or published_route(state.source_build, state.client_build)
        return _Way(replace(state, route=route), read_documents(route[state.patched :], kept))
    except SptmodError as error:
        return _Way(state, refusal=type(error)(f"{_builds(state)} {error}"))


def _originals(documents: Sequence[PatchDocument]) -> list[str]:
    """Return the files of the game the first patch is known to change; those in bundles are not known yet."""
    return [entry.path for document in documents[:1] for entry in document.entries if entry.kind == "delta"]


def _with_space(
    plan: NewInstallationPlan, target: Path, copy: CopyPlan, way: _Way, release: SptRelease
) -> NewInstallationPlan:
    """Add to ``plan`` how much space it takes and whether the disk of ``target`` has it."""
    is_shared = shares_data(copy.source, target)
    disk_size, free = _disk_of(target)
    unfinished = Unfinished(target)
    needed = 0
    left = 0
    if plan.copy_size:
        left = plan.copy_size - _copied(copy, unfinished.client)
        needed += 0 if is_shared else left
    if way.documents:
        missing = missing_size(way.documents, unfinished.patches)
        rewritten = plan.source.size // _REWRITTEN_SHARE if is_shared else max(copy.sizes, default=0)
        if not missing:
            # A patch that cannot be read is refused with its reason when it is applied.
            with suppress(SptmodError, OSError):
                rewritten = _space_to_patch(unfinished, way.state, way.documents, is_shared)
        needed += missing + rewritten
    if EXTRACT not in way.state.done:
        needed += _space_for_release(release, disk_size)
    return replace(
        plan,
        copy_size=left,
        shares_data=is_shared,
        needed_space=needed,
        free_space=free,
        problem=_shortage(target, needed, free),
    )


def _space_to_patch(
    unfinished: Unfinished, state: InstallationState, documents: Sequence[PatchDocument], is_shared: bool
) -> int:
    """Return how much space the downloaded patches take, looking at what they rewrite."""
    # Kept right before the copy began, so what is newer was made by a patch.
    first = unfinished.patches / state.route[0].document_sha256
    return space_to_patch(
        unfinished.client,
        documents,
        unfinished.patches.joinpath,
        is_shared=is_shared,
        copied_at=first.stat().st_mtime_ns,
    )


def _space_for_release(release: SptRelease, disk_size: int) -> int:
    """Return how much space adding ``release`` takes on the disk of ``disk_size``."""
    download = _download_size(release)
    needed = 2 * _UNPACKED_PER_DOWNLOADED * download
    # Parts of one disk can have different device numbers, but not different sizes.
    return needed + (download if shutil.disk_usage(download_cache_dir()).total == disk_size else 0)


def _disk_of(target: Path) -> tuple[int, int]:
    """Return the size of the disk ``target`` belongs on and what is free there; the folder may not exist yet."""
    disk = shutil.disk_usage(next(folder for folder in (target, *target.parents) if folder.exists()))
    return disk.total, disk.free


def _shortage(target: Path, needed: int, free: int) -> str:
    """Say that the disk of ``target`` is too small, "" when it is not."""
    if needed <= free:
        return ""
    return (
        f"There is not enough space for {target}: about {needed / 1e9:.1f} GB are needed "
        f"and {free / 1e9:.1f} GB are free."
    )


def _steps(way: _Way, copy_size: int, patch_size: int, release: SptRelease) -> list[PlannedStep]:
    """Return the steps that are left to do."""
    steps = [PlannedStep(CHECK, "Check the game and the folder")]
    if COPY not in way.state.done:
        steps.append(PlannedStep(COPY, "Copy your game", copy_size))
    if way.documents:
        steps += [
            PlannedStep(PATCH_DOWNLOAD, "Download the patches for the copy", patch_size),
            PlannedStep(PATCH, f"Turn the copy back to build {way.state.client_build}"),
        ]
    if EXTRACT not in way.state.done:
        size = _download_size(release)
        steps += [
            PlannedStep(DOWNLOAD, f"Download SPT {release.version}", size),
            PlannedStep(EXTRACT, f"Add SPT {release.version} to the copy", size * _UNPACKED_PER_DOWNLOADED),
        ]
    return [*steps, PlannedStep(SETUP, "Set up the new installation in sptmod")]


def _download_size(release: SptRelease) -> int:
    """Return how many bytes the archive of ``release`` has, estimated when nobody says."""
    return release.content_length or _USUAL_DOWNLOAD_BYTES


def _release(wanted: str | None, found: InstallationState | None) -> SptRelease:
    """Return the release ``wanted`` names, the newest one for ``None``.

    An unfinished installation that holds its release already needs no source,
    and a version from the stored listing asks for no fresh one.
    """
    if wanted is None:
        newest = next(iter(_offered(refresh=True)), None)
        if newest is None:
            raise SptReleaseUnavailableError("No SPT version is offered for download right now.")
        return newest
    if found is not None and EXTRACT in found.done and compare_versions(wanted, found.spt_version) == 0:
        return SptRelease(found.spt_version, str(found.client_build), UNKNOWN_DATE, "", "", "", None)
    for refresh in (False, True):
        for release in _offered(refresh):
            if compare_versions(release.version, wanted) == 0:
                return release
    raise SptReleaseUnavailableError(f"SPT {wanted} is not offered for download.")


def _offered(refresh: bool) -> list[SptRelease]:
    """Return the releases that have a download and name the game they need, the highest version first."""
    usable = [
        release
        for release in installable_releases(refresh=refresh)
        if release.client_build and version_key(release.version) >= version_key(_OLDEST_SUPPORTED)
    ]
    return sorted(usable, key=lambda release: version_key(release.version), reverse=True)


def _verdict(build: int, needed: int) -> InstallationVerdict:
    """Return how the game of ``build`` stands to the build a release needs."""
    if build == needed:
        return "fits"
    return "newer" if build > needed else "too_old"


def _message(verdict: InstallationVerdict, state: InstallationState) -> str:
    """Say how a game that can be used stands to the release."""
    if verdict == "fits":
        return f"Your game fits: SPT {state.spt_version} needs build {state.client_build}."
    return f"{_builds(state)} The copy is turned back to that build; your own game stays as it is."


def _builds(state: InstallationState) -> str:
    """Say which build the game has and which one is needed."""
    return (
        f"Your game has build {state.source_build}, but SPT {state.spt_version} needs build {state.client_build}."
    )


def _is_same(one: InstallationState, other: InstallationState) -> bool:
    """Return whether both states are about the same game and SPT version."""
    return (one.source, one.spt_version) == (other.source, other.spt_version)


def _other_installation(target: Path, found: InstallationState) -> str:
    """Say what is unfinished in ``target`` instead of what was asked for."""
    return (
        f"{target} holds an unfinished installation of SPT {found.spt_version} made from {found.source}. "
        f"Choose the same game and version to continue it, or another folder."
    )


def _copied(copy: CopyPlan, client: Path) -> int:
    """Return how many bytes of ``copy`` are in ``client`` already."""
    done = 0
    for file, size in zip(copy.files, copy.sizes, strict=True):
        place = client / file
        if place.is_file() and place.stat().st_size == size:
            done += size
    return done


def _drop_others(client: Path, files: Collection[Path]) -> None:
    """Remove what an interrupted copy left in ``client`` that is none of ``files``."""
    wanted = {client / file for file in files}
    for folder, _, names in os.walk(client, topdown=False):
        for name in names:
            if Path(folder, name) not in wanted:
                Path(folder, name).unlink()
        if not os.listdir(folder):
            os.rmdir(folder)


def _move_into(folder: Path, place: Path, check: Callable[[], None]) -> Iterator[Path]:
    """Move every file of ``folder`` to its place below ``place`` and yield where it went.

    The game takes names in any casing for the same file, so they are here.
    """
    there = {entry.name.casefold(): entry for entry in place.iterdir()}
    for entry in sorted(folder.iterdir()):
        target = there.get(entry.name.casefold(), place / entry.name)
        if entry.is_dir():
            target.mkdir(exist_ok=True)
            yield from _move_into(entry, target, check)
        else:
            check()
            os.replace(entry, target)
            yield target


def _runtime_name(client: Path, target: Path) -> str:
    """Return the name of the server folder, which may have moved up already."""
    return next(
        (name for name in RUNTIME_DIR_NAMES if (client / name).is_dir() or (target / name).is_dir()),
        RUNTIME_DIR_NAMES[0],
    )


def _absolute(path: Path) -> Path:
    """Return ``path`` as an absolute one without ``..``."""
    return Path(os.path.abspath(path.expanduser()))


__all__ = [
    "CancelResult",
    "InstallableRelease",
    "InstallationVerdict",
    "LiveClient",
    "NewInstallationPlan",
    "NewInstallationResult",
    "PlannedStep",
    "cancel_new_installation",
    "create_new_installation",
    "find_live_clients",
    "list_installable_releases",
    "plan_new_installation",
]
