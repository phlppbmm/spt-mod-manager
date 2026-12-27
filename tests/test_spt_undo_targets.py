"""What undoing an SPT change takes back, and what it must never take back.

A folder set up before sptmod recorded the SPT program files holds them in no
early state, so "going back" to that state means deleting SPT. Each test builds
a complete synthetic installation, records it with real git the way older or
current versions do, and compares the whole folder.

These already held and guard against regressions: the folder whose program
files were never recorded, the undo in a folder recorded from the start, and
the hand-edited configuration that is not recorded yet.
"""

import contextlib
import json
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from conftest import invoke_rpc, legacy_whitelist_repo
from fixture_types import MakeArchive
from fixtures_spt import BUILD, SptReleaseSource
from game_sequences import GameState, capture, git, managed_files
from spt_installation import (
    ALL_LAYOUTS,
    OLD_STYLE_SUBJECT,
    SERIES_4_1,
    Series,
    apply_release,
    build_installation,
    record_everything,
    record_with_old_style_commit,
    sweep_old_style,
    undo_by_service,
    update_outside,
)
from sptmod.cli import app
from sptmod.core import services

# Every change waits until the disk has written everything, which a slow one can take seconds for.
pytestmark = pytest.mark.timeout(60)

type Undo = Callable[[Path], str]
type Record = Callable[[Path], None]

NOTHING_LEFT = "to undo"


def _undo_by_rpc(root: Path) -> str:
    """Undo the way the desktop app does and return its answer."""
    _, lines = invoke_rpc("revert_spt_update", {"path": str(root)})
    return json.dumps(lines)


def _undo_by_cli(root: Path, *options: str, answer: str | None = None) -> str:
    """Run ``sptmod spt downgrade`` in the game folder and return what it prints."""
    with contextlib.chdir(root):
        return CliRunner().invoke(app, ["spt", "downgrade", *options], input=answer).output


def _undo_by_confirmed_cli(root: Path) -> str:
    """Run ``sptmod spt downgrade --yes`` in the game folder and return what it prints."""
    return _undo_by_cli(root, "--yes")


SURFACES = pytest.mark.parametrize(
    "undo", [undo_by_service, _undo_by_rpc, _undo_by_confirmed_cli], ids=["service", "rpc", "cli"]
)
LAYOUTS = pytest.mark.parametrize("series", ALL_LAYOUTS)


def _assert_nothing_to_undo(root: Path, before: GameState, told: str) -> None:
    """Assert the folder is exactly ``before`` and the user was told why."""
    assert capture(root).differences(before) == []
    assert NOTHING_LEFT in told


def _without_whitelist(root: Path) -> dict[str, tuple[bytes, bool]]:
    """Return the files of the folder except the list of what sptmod looks after."""
    return {path: entry for path, entry in managed_files(root).items() if path != ".gitignore"}


# --- folders set up with the older whitelist ----------------------------------


@SURFACES
@LAYOUTS
def test_undo_never_takes_back_the_recording_of_spt_itself(tmp_path: Path, undo: Undo, series: Series) -> None:
    """The old-style commit that swept all program files in is no SPT change.

    Taking it back deletes the server, SPT_Data, the BepInEx runtime and the
    loader, and reports success.
    """
    root = build_installation(tmp_path / "game", series)
    record_with_old_style_commit(root)
    before = capture(root)

    told = undo(root)

    _assert_nothing_to_undo(root, before, told)


@LAYOUTS
def test_undo_after_the_first_mod_operation_leaves_spt_alone(
    tmp_path: Path, make_archive: MakeArchive, series: Series
) -> None:
    """Installing a mod records SPT for the first time; undo does not take that back.

    Same danger as with the old-style commit, but here sptmod itself does the
    recording, as it does for every folder that was not touched since.
    """
    root = build_installation(tmp_path / "game", series)
    legacy_whitelist_repo(root)
    services.install_from_archive(root, make_archive({"BepInEx/plugins/CoolPlugin.dll": "MZ"}, "zip"))
    before = capture(root)

    told = undo_by_service(root)

    _assert_nothing_to_undo(root, before, told)


@SURFACES
@LAYOUTS
def test_undo_in_a_folder_whose_program_files_were_never_recorded_changes_no_file(
    tmp_path: Path, undo: Undo, series: Series
) -> None:
    """Before anything recorded SPT there is nothing to go back to; asking twice changes nothing.

    The list of what sptmod looks after may be brought up to date and the
    program files may be recorded on the way, which is why a second undo has to
    stay harmless as well.
    """
    root = build_installation(tmp_path / "game", series)
    legacy_whitelist_repo(root)
    before = _without_whitelist(root)

    told = [undo(root), undo(root)]

    assert _without_whitelist(root) == before
    assert all(NOTHING_LEFT in answer for answer in told)


@LAYOUTS
def test_undo_does_not_fall_back_to_a_state_without_the_loader(tmp_path: Path, series: Series) -> None:
    """An SPT update that was recorded together with the first record of BepInEx stays.

    For a while sptmod recorded the server and SPT_Data but neither
    BepInEx/core nor the loader. The state before that commit holds a server,
    but going back to it leaves a game that no longer loads any mod. There is
    a change to undo, so the refusal has to give that reason instead.
    """
    root = build_installation(tmp_path / "game", series)
    legacy_whitelist_repo(root)
    git(root, "add", "--force", series.server, f"{series.runtime}/SPT_Data")
    git(root, "commit", "--quiet", "-m", "chore: program files without the loader")
    update_outside(root, series, series.installed, series.newer)
    sweep_old_style(root)
    before = capture(root)

    told = undo_by_service(root)

    assert capture(root).differences(before) == []
    assert "went back" not in told
    assert "There is no SPT version change" not in told


# --- real SPT changes ---------------------------------------------------------

RECORDINGS = pytest.mark.parametrize(
    "record",
    [record_everything, record_with_old_style_commit],
    ids=["recorded-from-the-start", "older-whitelist"],
)


@RECORDINGS
@LAYOUTS
def test_undoing_steps_back_one_spt_change_at_a_time_and_then_stops(
    tmp_path: Path,
    spt_release_source: SptReleaseSource,
    make_archive: MakeArchive,
    *,
    record: Record,
    series: Series,
) -> None:
    """A release applied by sptmod and an update made outside are undone one by one.

    After both are gone the folder is the one from the start, and a further
    undo changes nothing instead of taking back the recording of SPT itself.
    """
    root = build_installation(tmp_path / "game", series)
    record(root)
    at_start = capture(root)
    apply_release(spt_release_source, make_archive, root, series, series.newer)
    after_release = capture(root)
    update_outside(root, series, series.newer, series.newest)
    services.snapshot(root, "played a raid")

    first = services.revert_spt_update(root)
    assert capture(root).files == after_release.files
    second = services.revert_spt_update(root)
    back_at_start = capture(root)
    told = undo_by_service(root)

    assert (first.previous_version, first.version) == (series.newest, series.newer)
    assert (second.previous_version, second.version) == (series.newer, series.installed)
    assert back_at_start.files == at_start.files
    _assert_nothing_to_undo(root, back_at_start, told)


@RECORDINGS
@LAYOUTS
def test_undo_takes_back_an_outside_update_nothing_has_recorded_yet(
    tmp_path: Path, record: Record, series: Series
) -> None:
    """An update made with the official installer can be undone right away.

    The change is only in the folder so far. It has to be secured before undo
    looks for the latest change, or undo misses it.
    """
    root = build_installation(tmp_path / "game", series)
    record(root)
    before = capture(root)
    update_outside(root, series, series.installed, series.newer)

    told = undo_by_service(root)

    after = capture(root)
    assert told == f"went back to {series.installed}"
    assert after.files == before.files
    assert not after.unrecorded
    assert len(after.history) == len(before.history) + 2


def test_undo_prefers_an_unrecorded_outside_update_to_an_older_release(
    tmp_path: Path, spt_release_source: SptReleaseSource, make_archive: MakeArchive
) -> None:
    """With a release applied before, undo still takes back the youngest change.

    Choosing before the pending update is secured goes for the applied release
    and then fails, because the update rewrote its files.
    """
    series = SERIES_4_1
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    apply_release(spt_release_source, make_archive, root, series, series.newer)
    after_release = capture(root)
    update_outside(root, series, series.newer, series.newest)

    told = undo_by_service(root)

    assert told == f"went back to {series.newer}"
    assert capture(root).files == after_release.files


@pytest.mark.parametrize("by_sptmod", [True, False], ids=["applied-release", "outside-update"])
@pytest.mark.parametrize("new_file", [".doorstop_version", "SPT.Server.Linux"], ids=["loader-version", "linux-server"])
@LAYOUTS
def test_an_update_that_ships_a_program_file_for_the_first_time_can_be_undone(
    tmp_path: Path,
    spt_release_source: SptReleaseSource,
    make_archive: MakeArchive,
    *,
    series: Series,
    new_file: str,
    by_sptmod: bool,
) -> None:
    """The version before is whole without the file, so undo goes back to it and deletes the file.

    Taking every program file of the new version for a necessary part makes
    the state before look broken, and undo claims there is nothing to undo.
    """
    path = new_file if new_file.startswith(".") else f"{series.runtime}/{new_file}"
    root = build_installation(tmp_path / "game", series)
    (root / path).unlink(missing_ok=True)
    record_everything(root)
    before = capture(root)
    if by_sptmod:
        release = {**series.release(series.newer), path: "new"}
        spt_release_source.offer(make_archive(release, "zip"), version=series.newer, client_build=BUILD)
        services.apply_spt_release(root, series.newer)
    else:
        update_outside(root, series, series.installed, series.newer)
        (root / path).write_text("new", encoding="utf-8")
    assert (root / path).is_file()

    plan = _plan(root)
    told = undo_by_service(root)

    assert series.installed in plan
    assert told == f"went back to {series.installed}"
    assert capture(root).files == before.files


# --- hand-edited files of SPT ---------------------------------------------------


@pytest.mark.parametrize("recorded", [True, False], ids=["already-recorded", "not-recorded-yet"])
@LAYOUTS
def test_undo_passes_over_a_hand_edited_configuration(
    tmp_path: Path,
    spt_release_source: SptReleaseSource,
    make_archive: MakeArchive,
    *,
    series: Series,
    recorded: bool,
) -> None:
    """Undo goes back to the SPT version before and keeps the player's setting.

    The edit is recorded like any change of SPT's files. Taking the youngest of
    those back would drop the setting and leave the version as it is.
    """
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    before = capture(root)
    apply_release(spt_release_source, make_archive, root, series, series.newer)
    (root / series.core_config).write_text('{"port": 7070}', encoding="utf-8")
    if recorded:
        services.snapshot(root, "changed the port")

    told = undo_by_service(root)

    assert told == f"went back to {series.installed}"
    assert capture(root).files == {**before.files, series.core_config: (b'{"port": 7070}', False)}


def test_undo_refuses_when_the_player_edited_a_file_the_release_changed(
    tmp_path: Path, spt_release_source: SptReleaseSource, make_archive: MakeArchive
) -> None:
    """Going back would lose the edit, so undo names the file and changes nothing."""
    series = SERIES_4_1
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    apply_release(spt_release_source, make_archive, root, series, series.newer)
    (root / series.changing_config).write_text("edited by hand", encoding="utf-8")
    services.snapshot(root, "edited the settings")
    before = capture(root)

    told = undo_by_service(root)

    assert capture(root).differences(before) == []
    assert series.changing_config in told


def test_undo_does_not_take_a_hand_edited_configuration_for_an_spt_change(tmp_path: Path) -> None:
    """With only an edit on record there is nothing to undo, and the edit stays."""
    series = SERIES_4_1
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    (root / series.core_config).write_text('{"port": 7070}', encoding="utf-8")
    services.snapshot(root, "changed the port")
    before = capture(root)
    assert before.history[-1] == OLD_STYLE_SUBJECT

    told = undo_by_service(root)

    _assert_nothing_to_undo(root, before, told)


# --- saying what an undo would do ------------------------------------------------
#
# The fields of the answer of ``plan_spt_undo`` are not pinned, only that it
# names both versions, or that there is nothing to undo, and changes nothing.


def _plan(root: Path) -> str:
    """Ask what an undo would take back, the way the desktop app does."""
    exit_code, lines = invoke_rpc("plan_spt_undo", {"path": str(root)})
    assert exit_code == 0, lines
    return json.dumps(lines)


@pytest.mark.parametrize("recorded", [True, False], ids=["already-recorded", "not-recorded-yet"])
@LAYOUTS
def test_the_plan_names_the_versions_and_changes_nothing(tmp_path: Path, series: Series, recorded: bool) -> None:
    """The plan covers the change an undo would pick, also one that is still pending."""
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    update_outside(root, series, series.installed, series.newer)
    if recorded:
        services.snapshot(root, "played a raid")
    before = capture(root)

    plan = _plan(root)

    assert series.newer in plan
    assert series.installed in plan
    assert capture(root).differences(before) == []


@LAYOUTS
def test_the_plan_says_when_there_is_nothing_to_undo(tmp_path: Path, series: Series) -> None:
    """In a folder with the old-style commit the plan offers no undo."""
    root = build_installation(tmp_path / "game", series)
    record_with_old_style_commit(root)
    before = capture(root)

    plan = _plan(root)

    _assert_nothing_to_undo(root, before, plan)


def test_the_command_names_both_versions_before_it_asks(tmp_path: Path) -> None:
    """``spt downgrade`` says what it will undo, and "no" leaves everything as it is."""
    series = SERIES_4_1
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    update_outside(root, series, series.installed, series.newer)
    services.snapshot(root, "played a raid")
    before = capture(root)

    printed = _undo_by_cli(root, answer="n\n")

    assert series.newer in printed
    assert series.installed in printed
    assert capture(root).differences(before) == []


def test_the_command_does_not_ask_when_there_is_nothing_to_undo(tmp_path: Path) -> None:
    """``spt downgrade`` says so right away instead of asking for a confirmation."""
    root = build_installation(tmp_path / "game", SERIES_4_1)
    record_with_old_style_commit(root)
    before = capture(root)

    printed = _undo_by_cli(root)

    _assert_nothing_to_undo(root, before, printed)
    assert "[y/n]" not in printed.lower()
