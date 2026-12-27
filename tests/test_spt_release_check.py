"""A release that is not a whole SPT never replaces the installed one.

Applying a release deletes the program files it does not ship, so an archive
with an unexpected layout would leave a folder without SPT. Each test publishes
an archive on the mocked release source and compares the complete folder.

A release may lack only what the folder does not have either; SPT 5 is stricter,
see ``test_spt5_release.py``. The valid
releases were applied before the check existed, too; those tests guard against
a check that is too strict.
"""

import contextlib
import json
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from conftest import invoke_rpc
from fixture_types import MakeArchive
from fixtures_spt import BUILD, SptReleaseSource
from game_sequences import Files, capture
from spt_installation import (
    ALL_LAYOUTS,
    BOTH_LAYOUTS,
    SERIES_4_1,
    Series,
    build_installation,
    record_everything,
)
from sptmod.cli import app
from sptmod.core import services
from sptmod.core.errors import ArchiveError

type Change = Callable[[Files, Series], Files]
type Apply = Callable[[Path, str], str]

LAYOUTS = pytest.mark.parametrize("series", ALL_LAYOUTS)


def _without_data(members: Files, series: Series) -> Files:
    """Leave the whole SPT_Data folder out."""
    return {path: content for path, content in members.items() if f"{series.runtime}/SPT_Data/" not in path}


def _with_only_logs_as_data(members: Files, series: Series) -> Files:
    """Keep nothing of SPT_Data but a log, which no installation takes over."""
    return {**_without_data(members, series), f"{series.runtime}/SPT_Data/logs/z.log": "log"}


def _without_bepinex_core(members: Files, series: Series) -> Files:
    """Leave the BepInEx runtime out."""
    del series
    return {path: content for path, content in members.items() if not path.startswith("BepInEx/core/")}


def _in_a_wrapper_folder(members: Files, series: Series) -> Files:
    """Put everything one folder deeper than a release has it."""
    return {f"SPT-{series.newer}/{path}": content for path, content in members.items()}


def _without_file(name: str) -> Change:
    """Return a change that leaves the one file ``name`` out."""

    def _change(members: Files, series: Series) -> Files:
        del series
        return {path: content for path, content in members.items() if not path.endswith(name)}

    return _change


def _with_empty_file(name: str) -> Change:
    """Return a change that ships the one file ``name`` without content."""

    def _change(members: Files, series: Series) -> Files:
        del series
        return {path: b"" if path.endswith(name) else content for path, content in members.items()}

    return _change


# Every file an installation has to keep when it has it, as a release names it.
ESSENTIAL = (
    "SPT.Server.exe",
    "SPT.Server.Linux",
    "SPT.Server.dll",
    "SPT_Data/database/templates/items.json",
    "winhttp.dll",
    "doorstop_config.ini",
)


def _unchanged(members: Files, series: Series) -> Files:
    """Ship the release as it is."""
    del series
    return members


def _apply_by_service(root: Path, version: str) -> str:
    """Apply ``version`` and return the message it was refused with, empty when applied."""
    try:
        services.apply_spt_release(root, version)
    except ArchiveError as error:
        return str(error)
    return ""


def _apply_by_rpc(root: Path, version: str) -> str:
    """Apply ``version`` the way the desktop app does and return the last line it gets."""
    _, lines = invoke_rpc("apply_spt_release", {"path": str(root), "version": version})
    return json.dumps(lines[-1])


def _apply_by_cli(root: Path, version: str) -> str:
    """Run ``sptmod spt update`` in the game folder and return what it prints."""
    with contextlib.chdir(root):
        return CliRunner().invoke(app, ["spt", "update", version, "--yes"]).output


@pytest.mark.parametrize(
    ("change", "named"),
    [
        pytest.param(_without_data, "SPT_Data", id="no-data"),
        pytest.param(_with_only_logs_as_data, "SPT_Data", id="only-logs-as-data"),
        pytest.param(_without_bepinex_core, "BepInEx/core", id="no-bepinex-core"),
        pytest.param(_in_a_wrapper_folder, "SPT.Server", id="wrapper-folder"),
        *(pytest.param(_without_file(name), Path(name).name, id=f"no-{Path(name).name}") for name in ESSENTIAL),
        *(pytest.param(_with_empty_file(name), Path(name).name, id=f"empty-{Path(name).name}") for name in ESSENTIAL),
    ],
)
@LAYOUTS
def test_an_incomplete_release_is_refused_before_any_file_changes(
    tmp_path: Path,
    spt_release_source: SptReleaseSource,
    make_archive: MakeArchive,
    *,
    series: Series,
    change: Change,
    named: str,
) -> None:
    """The refusal names what is missing, and files, mods and history stay as they were."""
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    archive = make_archive(change(series.release(series.newer), series), "zip")
    spt_release_source.offer(archive, version=series.newer, client_build=BUILD)
    before = capture(root)

    message = _apply_by_service(root, series.newer)

    assert capture(root).differences(before) == []
    assert named in message
    assert services.status(root).spt_version == series.installed


@pytest.mark.parametrize("apply", [_apply_by_rpc, _apply_by_cli], ids=["rpc", "cli"])
def test_the_app_and_the_command_pass_the_refusal_on(
    tmp_path: Path, spt_release_source: SptReleaseSource, make_archive: MakeArchive, apply: Apply
) -> None:
    """A release in a wrapper folder is refused with the same words on every way in."""
    series = SERIES_4_1
    root = build_installation(tmp_path / "game", series)
    record_everything(root)
    archive = make_archive(_in_a_wrapper_folder(series.release(series.newer), series), "zip")
    spt_release_source.offer(archive, version=series.newer, client_build=BUILD)
    before = capture(root)

    told = apply(root, series.newer)

    assert capture(root).differences(before) == []
    assert "SPT.Server" in told


@pytest.mark.parametrize(
    "absent", [None, *ESSENTIAL], ids=["whole", *(f"never-had-{Path(name).name}" for name in ESSENTIAL)]
)
@pytest.mark.parametrize("series", BOTH_LAYOUTS)
def test_a_release_with_everything_the_folder_has_still_applies(
    tmp_path: Path,
    spt_release_source: SptReleaseSource,
    make_archive: MakeArchive,
    *,
    series: Series,
    absent: str | None,
) -> None:
    """The program files are exactly those of the release afterwards; the profile stays.

    ``absent`` is missing in the installation and in the release alike, as in a
    version that never shipped it, and is not asked for.
    """
    change = _unchanged if absent is None else _without_file(absent)
    root = build_installation(tmp_path / "game", series)
    old = change(series.program(series.installed), series)
    for path in series.program(series.installed).keys() - old.keys():
        (root / path).unlink()
    record_everything(root)
    archive = make_archive(change(series.release(series.newer), series), "zip")
    spt_release_source.offer(archive, version=series.newer, client_build=BUILD)
    before = capture(root)

    assert _apply_by_service(root, series.newer) == ""

    after = capture(root)
    new = change(series.program(series.newer), series)
    kept = {path: entry[0] for path, entry in before.files.items() if path not in old}
    shipped = {path: content.encode() if isinstance(content, str) else content for path, content in new.items()}
    assert {path: entry[0] for path, entry in after.files.items()} == {**kept, **shipped}
    assert after.history == [*before.history, f"spt: {series.newer}"]
    assert not after.unrecorded
