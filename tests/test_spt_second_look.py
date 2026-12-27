"""SPT changes that look like one thing and are another.

An update can arrive in pieces, one per server program; a file can change and
change back; a release can hold two SPT folders; and a version can be nowhere
to be read. Each test builds a complete synthetic installation, records it with
real git and compares the whole folder, the plan and the undo.

Guards that already held: server programs replaced more than a day apart are
two updates, and a release holding the server library applies.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from fault_injection import Scenario, interrupt_halfway
from fixture_types import MakeArchive
from fixtures_spt import BUILD, SptReleaseSource
from game_sequences import capture, git, write_files
from spt_installation import (
    ALL_LAYOUTS,
    SERIES_4_1,
    Series,
    apply_release,
    build_installation,
    record_everything,
    undo_by_service,
    update_outside,
)
from sptmod.core import services
from sptmod.core.errors import ArchiveError

# Every change waits until the disk has written everything, which a slow one can take seconds for.
pytestmark = pytest.mark.timeout(60)

LAYOUTS = pytest.mark.parametrize("series", ALL_LAYOUTS)
NO_CHANGE = "There is no SPT version change to undo."
WHEN = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
CORE_LIBRARY = "SPTarkov.Server.Core.dll"


def _record_at(monkeypatch: pytest.MonkeyPatch, root: Path, when: datetime) -> None:
    """Secure what changed in the folder as if it were ``when``."""
    monkeypatch.setenv("GIT_AUTHOR_DATE", when.isoformat())
    monkeypatch.setenv("GIT_COMMITTER_DATE", when.isoformat())
    services.snapshot(root, "played a raid")


def _assert_refused(root: Path) -> None:
    """Assert that plan and undo refuse for the same reason, which is not that nothing changed."""
    before = capture(root)
    plan = services.plan_spt_undo(root)
    told = undo_by_service(root)
    assert not capture(root).differences(before)
    assert (plan.available, plan.reason) == (False, told)
    assert told != NO_CHANGE


# --- one update, one program at a time ----------------------------------------


@pytest.mark.parametrize("windows_first", [True, False], ids=["windows-first", "linux-first"])
@LAYOUTS
def test_an_update_copied_one_server_program_at_a_time_cannot_be_undone_halfway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, series: Series, windows_first: bool
) -> None:
    """Both server programs of one update were recorded minutes apart.

    Undoing the second alone leaves one server of the new version next to one
    of the old, so it has to be refused like any other update in parts.
    """
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    newer = series.program(series.newer)
    programs = [series.server, f"{series.runtime}/SPT.Server.Linux"]
    for number, program in enumerate(programs if windows_first else reversed(programs)):
        write_files(root, {program: newer[program]})
        _record_at(monkeypatch, root, WHEN + timedelta(minutes=10 * number))

    _assert_refused(root)


def test_server_programs_replaced_days_apart_are_two_updates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The younger of two separate changes goes back alone."""
    series = SERIES_4_1
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    newer = series.program(series.newer)
    write_files(root, {series.server: newer[series.server]})
    _record_at(monkeypatch, root, WHEN)
    between = capture(root)
    linux = f"{series.runtime}/SPT.Server.Linux"
    write_files(root, {linux: newer[linux]})
    _record_at(monkeypatch, root, WHEN + timedelta(days=2))

    undo_by_service(root)

    assert capture(root).files == between.files


# --- what is a part of a change and what is not -------------------------------


@LAYOUTS
def test_a_change_before_a_release_sptmod_applied_does_not_stop_its_undo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    spt_release_source: SptReleaseSource,
    make_archive: MakeArchive,
    series: Series,
) -> None:
    """sptmod wrote every program file itself, so nothing from before belongs to it.

    Going back restores the folder as it was right before the release, the
    changed data file included.
    """
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    write_files(root, {series.data_file: "from somewhere else"})
    _record_at(monkeypatch, root, WHEN)
    before = capture(root)
    monkeypatch.setenv("GIT_COMMITTER_DATE", (WHEN + timedelta(minutes=10)).isoformat())
    apply_release(spt_release_source, make_archive, root, series, series.newer)

    assert services.plan_spt_undo(root).available
    assert undo_by_service(root) == f"went back to {series.installed}"
    assert capture(root).files == before.files


@pytest.mark.parametrize("first", [True, False], ids=["before-the-update", "after-the-update"])
def test_a_file_that_changed_and_changed_back_is_no_part_of_an_update(tmp_path: Path, first: bool) -> None:
    """Only what differs in the end can leave a mixture behind.

    Two steps of the history touch the data file, and together they leave it as
    it was, so the undo gives a whole SPT.
    """
    series = SERIES_4_1
    root = build_installation(tmp_path / "game", series)
    write_files(root, {series.data_file: "original"})
    record_everything(root)
    start = capture(root)

    def change_and_change_back() -> None:
        for content in ("tried something", "original"):
            write_files(root, {series.data_file: content})
            services.snapshot(root, "played a raid")

    if first:
        change_and_change_back()
    write_files(root, {series.server: series.program(series.newer)[series.server]})
    services.snapshot(root, "played a raid")
    if not first:
        change_and_change_back()

    assert services.plan_spt_undo(root).available
    assert undo_by_service(root) == f"went back to {series.installed}"
    assert capture(root).files == start.files


# --- releases -----------------------------------------------------------------


@LAYOUTS
def test_a_release_with_two_spt_folders_is_refused(
    tmp_path: Path, spt_release_source: SptReleaseSource, make_archive: MakeArchive, series: Series
) -> None:
    """Nobody can tell which of the two folders is meant, so nothing is written.

    Both names stand for the one SPT folder of the installation. Taking both
    would mix the files of two versions, whichever happens to come last.
    """
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    other = {"SPT": "SPT_Runtime", "SPT_Runtime": "SPT"}[series.runtime]
    second = {
        path.replace(f"{series.runtime}/", f"{other}/", 1): content
        for path, content in series.release(series.newest).items()
        if path.startswith(f"{series.runtime}/")
    }
    archive = make_archive({**series.release(series.newer), **second}, "zip")
    spt_release_source.offer(archive, version=series.newer, client_build=BUILD)
    before = capture(root)

    with pytest.raises(ArchiveError):
        services.apply_spt_release(root, series.newer)

    assert not capture(root).differences(before)


@pytest.mark.parametrize("content", [None, b""], ids=["missing", "empty"])
@LAYOUTS
def test_a_release_without_the_core_library_of_the_server_is_refused(
    tmp_path: Path,
    spt_release_source: SptReleaseSource,
    make_archive: MakeArchive,
    *,
    series: Series,
    content: bytes | None,
) -> None:
    """The server does not start without it, so the installed one must not be deleted."""
    root = build_installation(tmp_path / "game", series)
    library = f"{series.runtime}/{CORE_LIBRARY}"
    write_files(root, {library: "core of the installed version"})
    record_everything(root)
    release = series.release(series.newer)
    release.pop(library, None)
    release |= {} if content is None else {library: content}
    spt_release_source.offer(make_archive(release, "zip"), version=series.newer, client_build=BUILD)
    before = capture(root)

    with pytest.raises(ArchiveError, match=CORE_LIBRARY):
        services.apply_spt_release(root, series.newer)

    assert not capture(root).differences(before)


def test_a_release_with_the_core_library_applies(
    tmp_path: Path, spt_release_source: SptReleaseSource, make_archive: MakeArchive
) -> None:
    """Asking for the library does not stop the releases that have it."""
    series = SERIES_4_1
    root = build_installation(tmp_path / "game", series)
    library = f"{series.runtime}/{CORE_LIBRARY}"
    write_files(root, {library: "core of the installed version"})
    record_everything(root)
    release = series.release(series.newer) | {library: "core of the new version"}
    spt_release_source.offer(make_archive(release, "zip"), version=series.newer, client_build=BUILD)

    services.apply_spt_release(root, series.newer)

    assert (root / library).read_bytes() == b"core of the new version"
    assert services.status(root).spt_version == series.newer


@LAYOUTS
def test_undo_does_not_go_back_to_a_state_without_the_core_library(tmp_path: Path, series: Series) -> None:
    """The update brought the missing library back, so the state before it does not run."""
    root = build_installation(tmp_path / "game", series)
    (root / series.runtime / CORE_LIBRARY).unlink(missing_ok=True)
    record_everything(root)
    update_outside(root, series, series.installed, series.newer)
    write_files(root, {f"{series.runtime}/{CORE_LIBRARY}": "core of the new version"})
    services.snapshot(root, "played a raid")

    _assert_refused(root)


# --- versions nobody can read -------------------------------------------------


def test_an_undo_to_files_without_a_version_does_not_report_the_one_it_left(
    tmp_path: Path, spt_release_source: SptReleaseSource, make_archive: MakeArchive
) -> None:
    """The restored server names no version, so there is none, and none is remembered.

    Applying the release stored its version for the folder. That answer is
    about files that are gone now; repeating it would offer the player mods and
    updates for the wrong SPT.
    """
    series = SERIES_4_1
    root = build_installation(tmp_path / "game", series)
    write_files(root, {series.server: "a server that does not say its version"})
    record_everything(root)
    before = capture(root)
    assert services.status(root).spt_version == ""
    apply_release(spt_release_source, make_archive, root, series, series.newer)
    assert services.status(root).spt_version == series.newer

    plan = services.plan_spt_undo(root)
    result = services.revert_spt_update(root)

    assert capture(root).files == before.files
    assert (plan.available, plan.to_version) == (True, "")
    assert (result.previous_version, result.version) == (series.newer, "")
    assert services.status(root).spt_version == ""
    assert git(root, "status", "--porcelain", "--untracked-files=no") == ""


# --- what the undo looks at ---------------------------------------------------


def test_an_undo_an_older_version_made_is_not_undone_again(
    tmp_path: Path, spt_release_source: SptReleaseSource, make_archive: MakeArchive
) -> None:
    """Going back twice reaches the version before the one already taken back.

    Older versions undid a change without noting which one it was, so only the
    wording tells. Taking the same change back again would fail or go nowhere.
    """
    series = SERIES_4_1
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    original = capture(root).files
    apply_release(spt_release_source, make_archive, root, series, series.newer)
    apply_release(spt_release_source, make_archive, root, series, series.newest)
    git(root, "revert", "--no-edit", "HEAD")
    assert services.status(root).spt_version == series.newer

    assert undo_by_service(root) == f"went back to {series.installed}"

    assert capture(root).files == original
    assert undo_by_service(root) == NO_CHANGE


def test_a_release_with_the_same_server_is_no_version_to_go_back_from(
    tmp_path: Path, spt_release_source: SptReleaseSource, make_archive: MakeArchive
) -> None:
    """A corrected release that leaves both server programs alone changes no version.

    There is nothing to undo, and saying so must not touch the corrected data.
    """
    series = SERIES_4_1
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    installed = series.release(series.installed)
    release = {**series.release(series.newer), **{path: installed[path] for path in installed if "SPT.Server" in path}}
    spt_release_source.offer(make_archive(release, "zip"), version=series.newer, client_build=BUILD)
    services.apply_spt_release(root, series.newer)
    before = capture(root)

    plan = services.plan_spt_undo(root)

    assert (plan.available, plan.reason) == (False, NO_CHANGE)
    assert undo_by_service(root) == NO_CHANGE
    assert not capture(root).differences(before)


def test_an_update_of_the_linux_server_alone_can_be_undone(tmp_path: Path) -> None:
    """An installation without the Windows server goes back, too, without naming a version.

    Only that program carries the version, so the plan leaves it open instead
    of guessing.
    """
    series = SERIES_4_1
    root = build_installation(tmp_path / "game", series)
    (root / series.server).unlink()
    record_everything(root)
    before = capture(root)
    linux = f"{series.runtime}/SPT.Server.Linux"
    write_files(root, {linux: series.program(series.newer)[linux]})
    services.snapshot(root, "played a raid")

    plan = services.plan_spt_undo(root)

    assert (plan.available, plan.to_version) == (True, "")
    assert services.revert_spt_update(root).version == ""
    assert capture(root).files == before.files


@pytest.mark.timeout(120)
def test_the_plan_takes_no_interrupted_change_for_an_update(
    tmp_path: Path, spt_release_source: SptReleaseSource, make_archive: MakeArchive
) -> None:
    """Half a release in the folder is nothing to go back from.

    The next operation puts the old files back first, so the plan says what
    will be true then: nothing has changed.
    """
    series = SERIES_4_1
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    before = capture(root)
    archive = make_archive(series.release(series.newer), "zip")
    spt_release_source.offer(archive, version=series.newer, client_build=BUILD)
    interrupt_halfway(
        Scenario(
            template=root,
            operation=lambda path: services.apply_spt_release(path, series.newer),
            follow_up=services.status,
            scratch=tmp_path / "scratch",
        )
    )
    assert capture(root).files != before.files

    plan = services.plan_spt_undo(root)

    assert (plan.available, plan.reason) == (False, NO_CHANGE)
    assert undo_by_service(root) == NO_CHANGE
    assert not capture(root).differences(before)
