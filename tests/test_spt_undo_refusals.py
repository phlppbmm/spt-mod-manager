"""Undoing an SPT change is refused whenever it would leave a mixture behind.

Only the youngest change of the server can be undone, and only as a whole: an
update made outside sptmod that was recorded in several parts, a state before
it that lacks a part SPT does not run without, and files that changed since all
stop it. The plan has to say the same beforehand, with the same words. Each
test compares the complete folder before and after.

The small changes that are no part of an update and the parts older than a day
guard against refusing too much; those undos already worked.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from fixture_types import MakeArchive
from fixtures_spt import SptReleaseSource
from game_sequences import Files, capture, write_files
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

LAYOUTS = pytest.mark.parametrize("series", ALL_LAYOUTS)
NO_CHANGE = "There is no SPT version change to undo."
WHEN = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


def _record_at(monkeypatch: pytest.MonkeyPatch, root: Path, when: datetime) -> None:
    """Secure what changed in the folder as if it were ``when``."""
    monkeypatch.setenv("GIT_AUTHOR_DATE", when.isoformat())
    monkeypatch.setenv("GIT_COMMITTER_DATE", when.isoformat())
    services.snapshot(root, "played a raid")


def _assert_refused(root: Path) -> str:
    """Assert that plan and undo refuse with one reason and change nothing; return the reason."""
    before = capture(root)
    plan = services.plan_spt_undo(root)
    told = undo_by_service(root)
    assert capture(root).differences(before) == []
    assert (plan.available, plan.reason) == (False, told)
    return told


# --- an update recorded in parts ----------------------------------------------------

# What belongs to the program of an SPT version besides the server executable,
# each as the content an update gives it.
PARTS = {
    "data": "SPT_Data/database/locales/extra.json",
    "server-library": "SPT.Server.dll",
    "bepinex": "BepInEx/core/BepInEx.dll",
    "loader": "winhttp.dll",
}


def _part(series: Series, path: str) -> Files:
    """Return the changed file of one part of an update."""
    in_root = path.startswith(("BepInEx", "winhttp"))
    return {path if in_root else f"{series.runtime}/{path}": "from the new version"}


@pytest.mark.parametrize("path", PARTS.values(), ids=PARTS.keys())
def test_a_part_recorded_before_the_server_change_stops_the_undo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """An update copied in two goes cannot be taken back halfway.

    sptmod recorded the first files while the rest was still missing. Undoing
    the server alone leaves the old server with files of the new version.
    """
    series = SERIES_4_1
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    write_files(root, _part(series, path))
    _record_at(monkeypatch, root, WHEN)
    write_files(root, {series.server: series.program(series.newer)[series.server]})
    _record_at(monkeypatch, root, WHEN + timedelta(minutes=10))

    assert _assert_refused(root) != NO_CHANGE


@pytest.mark.parametrize("by_sptmod", [True, False], ids=["applied-release", "outside-update"])
@LAYOUTS
def test_a_part_recorded_after_the_server_change_stops_the_undo(
    tmp_path: Path,
    spt_release_source: SptReleaseSource,
    make_archive: MakeArchive,
    *,
    series: Series,
    by_sptmod: bool,
) -> None:
    """Files that came later belong to the version in place and do not fit the one before."""
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    if by_sptmod:
        apply_release(spt_release_source, make_archive, root, series, series.newer)
    else:
        update_outside(root, series, series.installed, series.newer)
        services.snapshot(root, "played a raid")
    write_files(root, _part(series, PARTS["data"]))
    services.snapshot(root, "played another raid")

    assert _assert_refused(root) != NO_CHANGE


def test_a_part_nothing_has_recorded_yet_stops_the_undo_as_well(tmp_path: Path) -> None:
    """The rest of the update is in the folder only; plan and undo still take it into account.

    The undo may record it on the way, so only the files are compared.
    """
    series = SERIES_4_1
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    update_outside(root, series, series.installed, series.newer)
    services.snapshot(root, "played a raid")
    write_files(root, _part(series, PARTS["data"]))
    before = capture(root).files

    plan = services.plan_spt_undo(root)
    told = undo_by_service(root)

    assert capture(root).files == before
    assert (plan.available, plan.reason) == (False, told)
    assert told != NO_CHANGE


@pytest.mark.parametrize(
    ("earlier", "refused"),
    [(timedelta(hours=23), True), (timedelta(hours=25), False)],
    ids=["within-a-day", "more-than-a-day-before"],
)
def test_only_parts_of_the_same_day_belong_to_the_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, earlier: timedelta, refused: bool
) -> None:
    """A change of SPT's data from long before is none of the update's business."""
    series = SERIES_4_1
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    write_files(root, _part(series, PARTS["data"]))
    _record_at(monkeypatch, root, WHEN - earlier)
    before = capture(root)
    update_outside(root, series, series.installed, series.newer)
    _record_at(monkeypatch, root, WHEN)

    if refused:
        _assert_refused(root)
        return
    assert services.plan_spt_undo(root).available
    assert undo_by_service(root) == f"went back to {series.installed}"
    assert capture(root).files == before.files


def test_a_part_belongs_to_the_server_change_that_follows_it(tmp_path: Path) -> None:
    """With a part, an update and another update, only the older of the two is stuck."""
    series = SERIES_4_1
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    write_files(root, _part(series, PARTS["data"]))
    services.snapshot(root, "half of an update")
    update_outside(root, series, series.installed, series.newer)
    services.snapshot(root, "the other half")
    between = capture(root)
    update_outside(root, series, series.newer, series.newest)
    services.snapshot(root, "a whole update")

    assert undo_by_service(root) == f"went back to {series.newer}"
    assert capture(root).files == between.files
    assert _assert_refused(root) != NO_CHANGE


@pytest.mark.parametrize(
    "path",
    ["SPT_Runtime/SPT_Data/configs/http.json", "SPT_Runtime/sptLogger.json", "doorstop_config.ini"],
    ids=["configs", "runtime-json", "loader-settings"],
)
@pytest.mark.parametrize("first", [True, False], ids=["before-the-update", "after-the-update"])
def test_settings_are_no_part_of_an_update(tmp_path: Path, path: str, first: bool) -> None:
    """A setting edited around an update keeps the undo possible and survives it."""
    series = SERIES_4_1
    root = build_installation(tmp_path / "game", series)
    setting: Files = {path: '{"edited": true}'}
    write_files(root, {f"{series.runtime}/sptLogger.json": "{}"})
    record_everything(root)
    start = capture(root)
    changes: list[Files] = [setting, {series.server: series.program(series.newer)[series.server]}]
    for files in changes if first else reversed(changes):
        write_files(root, files)
        services.snapshot(root, "played a raid")

    assert services.plan_spt_undo(root).available
    assert undo_by_service(root) == f"went back to {series.installed}"
    assert capture(root).files == {**start.files, path: (b'{"edited": true}', False)}


# --- the state before lacks something --------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["SPT.Server.dll", "SPT_Data/database/templates/items.json", "winhttp.dll", "doorstop_config.ini"],
)
@LAYOUTS
def test_undo_does_not_go_back_to_a_state_without_an_essential_file(
    tmp_path: Path, series: Series, name: str
) -> None:
    """The update repaired the installation, so the state before it does not run.

    There is a change to undo, so the refusal names its own reason instead of
    claiming there is none.
    """
    root = build_installation(tmp_path / "game", series)
    (root / next(path for path in series.program(series.installed) if path.endswith(name))).unlink()
    record_everything(root)
    update_outside(root, series, series.installed, series.newer)
    services.snapshot(root, "played a raid")

    assert NO_CHANGE not in _assert_refused(root)


@LAYOUTS
def test_undo_does_not_delete_a_server_program_that_was_brought_back(
    tmp_path: Path, spt_release_source: SptReleaseSource, make_archive: MakeArchive, series: Series
) -> None:
    """Update, lose the Windows server to an antivirus program, install the same version again.

    The other server program is still there before that, so the state looks
    whole, but going back to it would delete the program once more.
    """
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    apply_release(spt_release_source, make_archive, root, series, series.newer)
    (root / series.server).unlink()
    apply_release(spt_release_source, make_archive, root, series, series.newer)
    assert (root / series.server).is_file()

    assert "SPT.Server.exe" in _assert_refused(root)


def test_undo_does_not_skip_the_youngest_server_change(tmp_path: Path) -> None:
    """When the youngest change cannot be undone, the one before it is not offered instead.

    The first update lost the loader and the second brought it back. Going
    back over both at once is nothing the player asked for.
    """
    series = SERIES_4_1
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    update_outside(root, series, series.installed, series.newer)
    (root / "winhttp.dll").unlink()
    services.snapshot(root, "the loader is gone")
    update_outside(root, series, series.newer, series.newest)
    services.snapshot(root, "the loader is back")

    assert NO_CHANGE not in _assert_refused(root)


# --- files that changed since --------------------------------------------------------------


@LAYOUTS
def test_the_plan_names_the_files_that_changed_since(
    tmp_path: Path, spt_release_source: SptReleaseSource, make_archive: MakeArchive, series: Series
) -> None:
    """A setting the release changed and the player edited makes the plan say no, like the undo."""
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    apply_release(spt_release_source, make_archive, root, series, series.newer)
    write_files(root, {series.changing_config: "edited by hand"})
    services.snapshot(root, "edited the settings")

    assert series.changing_config in _assert_refused(root)


def test_the_plan_sees_an_edit_nothing_has_recorded_yet(
    tmp_path: Path, spt_release_source: SptReleaseSource, make_archive: MakeArchive
) -> None:
    """The undo records the edit first and then refuses, so the plan must not promise it."""
    series = SERIES_4_1
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    apply_release(spt_release_source, make_archive, root, series, series.newer)
    write_files(root, {series.changing_config: "edited by hand"})
    before = capture(root)

    plan = services.plan_spt_undo(root)
    assert capture(root).differences(before) == []
    told = undo_by_service(root)

    assert (plan.available, plan.reason) == (False, told)
    assert series.changing_config in told
    assert capture(root).files == before.files


def test_the_plan_sees_a_file_a_mod_wrote_over(
    tmp_path: Path, spt_release_source: SptReleaseSource, make_archive: MakeArchive
) -> None:
    """A mod forced over a plugin of SPT blocks the undo, and the plan says so."""
    series = SERIES_4_1
    plugin = "BepInEx/plugins/spt/spt-core.dll"
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    apply_release(spt_release_source, make_archive, root, series, series.newer)
    services.install_from_archive(root, make_archive({plugin: "patched by a mod"}, "zip"), force=True)

    assert plugin in _assert_refused(root)
