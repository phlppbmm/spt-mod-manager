"""Putting a release of SPT 5 in place, and taking it back.

SPT 5 ships files in places SPT 4 has nothing in, and does not start without
some of them. An update has to bring all of them, leave none of the version
before behind and never touch what the player or the first start of the game
made. What the tests for every layout cover already is not repeated here.
"""

from collections.abc import Callable
from pathlib import Path

import pytest

from fault_injection import Fault, Operation, Scenario, problems_at_every_step
from fixture_types import MakeArchive
from fixtures_spt import BUILD, SptReleaseSource
from game_sequences import PLUGINS, Files, capture, mod_archive, write_files
from spt_installation import (
    BOTH_LAYOUTS,
    FIRST_START_FILES,
    SERIES_4_0,
    SERIES_4_1,
    SERIES_5_0,
    Series,
    apply_release,
    build_installation,
    record_before_spt5,
    record_everything,
    start_spt5_once,
    undo_by_service,
    update_outside,
)
from sptmod.core import services
from sptmod.core.errors import ArchiveError, SptReleaseUnavailableError

pytestmark = pytest.mark.timeout(180)

type Publish = Callable[[Files, str], None]
type Record = Callable[[Path], object]

UNITY_ZIP = "BepInEx/unity-libs/6000.5.7.zip"
# What SPT 5 does not start without, besides what every version needs.
NEEDED = (
    "version.dll",
    "winhttp.dll",
    "doorstop_config.ini",
    "dotnet/coreclr.dll",
    "dotnet/System.Private.CoreLib.dll",
    "BepInEx/core/BepInEx.Unity.IL2CPP.dll",
    "BepInEx/plugins/sptushonka/SPTushonka.Core.dll",
    "BepInEx/patchers/sptushonka-prepatch.dll",
    "SPT_Runtime/SPT.Server.dll",
    "SPT_Runtime/SPTarkov.Server.Core.dll",
    "SPT_Runtime/SPT_Data/database/templates/items.json",
)
SPT4_CLIENT_FILES = ("BepInEx/plugins/spt/spt-core.dll", "BepInEx/patchers/spt-prepatch.dll")
SETTINGS = {
    "BepInEx/config/BepInEx.cfg": "chosen by the player",
    "BepInEx/config/com.bepis.bepinex.configurationmanager.cfg": "chosen by the player as well",
}


@pytest.fixture(name="game")
def fixture_game(tmp_path: Path) -> Path:
    """An SPT 5 installation that was started once and is not set up yet."""
    root = build_installation(tmp_path / "game", SERIES_5_0)
    start_spt5_once(root)
    return root


@pytest.fixture(name="publish")
def fixture_publish(spt_release_source: SptReleaseSource, make_archive: MakeArchive) -> Publish:
    """Publish the given members as a release of the given version."""

    def _publish(members: Files, version: str) -> None:
        spt_release_source.offer(make_archive(members, "zip"), version=version, client_build=BUILD)

    return _publish


def _contents(root: Path, paths: Files | tuple[str, ...]) -> dict[str, str]:
    """Return the text of the files ``paths`` that exist."""
    return {path: (root / path).read_text(encoding="utf-8") for path in paths if (root / path).is_file()}


# --- what an update writes and deletes ----------------------------------------------


@pytest.mark.parametrize("record", [record_everything, record_before_spt5], ids=["set-up-today", "older-sptmod"])
def test_an_update_leaves_exactly_the_new_release_and_can_be_undone(
    game: Path, publish: Publish, record: Record
) -> None:
    """Files the new version dropped go in every place, everything else stays, and undo brings all of it back.

    The settings the release ships are the player's, and what the first start
    generated, also next to the zip of Unity libraries, belongs to nobody.
    """
    series = SERIES_5_0
    dropped = {
        "dotnet/dropped.dll": "old",
        "dotnet/deep/dropped.dll": "old",
        "BepInEx/core/dropped.dll": "old",
        "BepInEx/plugins/sptushonka/dropped.dll": "old",
        **dict.fromkeys(SPT4_CLIENT_FILES, "left over from SPT 4"),
    }
    write_files(game, {**dropped, **SETTINGS})
    record(game)
    before = capture(game).files
    release = series.release(series.newer)
    release["BepInEx/unity-libs/6000.5.8.zip"] = release.pop(UNITY_ZIP)
    release["BepInEx/config/com.bepis.bepinex.configurationmanager.cfg"] = "default of the release"
    release["dotnet/added.dll"] = "new"
    publish(release, series.newer)

    services.apply_spt_release(game, series.newer)

    assert not _contents(game, (*dropped, UNITY_ZIP))
    shipped = {path: content for path, content in release.items() if path in series.program(series.newer)}
    shipped["BepInEx/unity-libs/6000.5.8.zip"] = release["BepInEx/unity-libs/6000.5.8.zip"]
    shipped["dotnet/added.dll"] = "new"
    for path, content in shipped.items():
        assert (game / path).read_bytes() == (content.encode() if isinstance(content, str) else content)
    assert _contents(game, SETTINGS) == SETTINGS
    assert _contents(game, FIRST_START_FILES) == FIRST_START_FILES

    plan = services.plan_spt_undo(game)
    assert (plan.available, plan.from_version, plan.to_version) == (True, series.newer, series.installed)
    assert undo_by_service(game) == f"went back to {series.installed}"

    after = capture(game).files
    assert {path: entry for path, entry in after.items() if path != ".gitignore"} == {
        path: entry for path, entry in before.items() if path != ".gitignore"
    }
    assert _contents(game, FIRST_START_FILES) == FIRST_START_FILES


# --- what a release has to hold -------------------------------------------------------


@pytest.mark.parametrize("is_empty", [False, True], ids=["missing", "empty"])
@pytest.mark.parametrize("is_installed", [True, False], ids=["installed", "gone-from-the-folder"])
@pytest.mark.parametrize("path", [*NEEDED, UNITY_ZIP])
def test_a_release_without_a_file_spt5_needs_is_refused(
    game: Path, publish: Publish, path: str, *, is_installed: bool, is_empty: bool
) -> None:
    """It is named although the folder does not have it either: antivirus programs delete some of them."""
    series = SERIES_5_0
    if not is_installed:
        (game / path).unlink()
    record_everything(game)
    release = series.release(series.newer)
    del release[path]
    publish(release | ({path: b""} if is_empty else {}), series.newer)
    before = capture(game)

    with pytest.raises(ArchiveError) as refusal:
        services.apply_spt_release(game, series.newer)

    assert ("BepInEx/unity-libs" if path == UNITY_ZIP else path) in str(refusal.value)
    assert not capture(game).differences(before)


def test_applying_the_installed_release_again_brings_deleted_files_back(game: Path, publish: Publish) -> None:
    """That repairs what an antivirus program took away, whichever file it was."""
    series = SERIES_5_0
    record_everything(game)
    whole = {path: entry[0] for path, entry in capture(game).files.items()}
    for path in (*NEEDED, UNITY_ZIP):
        (game / path).unlink()
    publish(series.release(series.installed), series.installed)

    services.apply_spt_release(game, series.installed)

    assert {path: entry[0] for path, entry in capture(game).files.items()} == whole


# --- SPT 4 and SPT 5 never meet -----------------------------------------------------------


@pytest.mark.parametrize("damage", ["", *NEEDED[5:7]], ids=["whole", "no-bepinex-core", "no-plugin"])
@pytest.mark.parametrize("series", BOTH_LAYOUTS)
def test_a_release_of_spt5_never_goes_into_a_folder_of_spt4(
    tmp_path: Path, publish: Publish, series: Series, damage: str
) -> None:
    """Nobody can read the installed version, so only the files tell, also those of a damaged release."""
    root = build_installation(tmp_path / "game", series)
    write_files(root, {series.server: "no version in here"})
    record_everything(root)
    release = SERIES_5_0.release(SERIES_5_0.newer)
    release.pop(damage, None)
    publish(release, SERIES_5_0.newer)
    before = capture(root)

    with pytest.raises(SptReleaseUnavailableError, match="SPT 4"):
        services.apply_spt_release(root, SERIES_5_0.newer)

    assert not capture(root).differences(before)


@pytest.mark.parametrize(
    ("installed", "offered"),
    [(SERIES_4_0, SERIES_5_0), (SERIES_4_1, SERIES_5_0), (SERIES_5_0, SERIES_4_1)],
    ids=["5-for-4.0", "5-for-4.1", "4.1-for-5"],
)
def test_a_release_that_can_never_fit_is_not_downloaded(
    tmp_path: Path, spt_release_source: SptReleaseSource, installed: Series, offered: Series
) -> None:
    """Without a readable version the folder still tells, and the archive has several hundred megabytes."""
    root = build_installation(tmp_path / "game", installed)
    write_files(root, {installed.server: "no version in here"})
    record_everything(root)
    archive = tmp_path / "never-asked-for.7z"
    archive.write_bytes(b"no archive at all")
    download = spt_release_source.offer(archive, version=offered.newer, client_build=BUILD)

    with pytest.raises(SptReleaseUnavailableError, match="cannot go into this game folder"):
        services.apply_spt_release(root, offered.newer)

    assert not download.called


def test_a_release_with_the_files_of_another_spt_is_refused_whatever_its_name(
    tmp_path: Path, publish: Publish
) -> None:
    """The files of SPT 5 published as a version of SPT 4 would pass for a complete release."""
    root = build_installation(tmp_path / "game", SERIES_4_1)
    record_everything(root)
    publish(SERIES_5_0.release(SERIES_5_0.newer), SERIES_4_1.newer)
    before = capture(root)

    with pytest.raises(SptReleaseUnavailableError, match="cannot go into this game folder"):
        services.apply_spt_release(root, SERIES_4_1.newer)

    assert not capture(root).differences(before)


def test_a_release_of_spt4_never_goes_into_a_folder_of_spt5(game: Path, publish: Publish) -> None:
    """It is refused for what it is, not as a damaged download of SPT 5."""
    write_files(game, {SERIES_5_0.server: "no version in here"})
    record_everything(game)
    publish(SERIES_4_1.release(SERIES_4_1.newer), SERIES_4_1.newer)
    before = capture(game)

    with pytest.raises(SptReleaseUnavailableError, match="SPT 5"):
        services.apply_spt_release(game, SERIES_4_1.newer)

    assert not capture(game).differences(before)


@pytest.mark.parametrize(
    ("old", "new"), [(SERIES_4_1, SERIES_5_0), (SERIES_5_0, SERIES_4_1)], ids=["4-to-5", "5-to-4"]
)
def test_a_change_between_spt4_and_spt5_made_outside_is_not_undone(tmp_path: Path, old: Series, new: Series) -> None:
    """The game itself was exchanged as well, and that is nothing sptmod records."""
    root = build_installation(tmp_path / "game", old)
    record_everything(root)
    for path in (*old.program(old.installed), "GameAssembly.dll"):
        (root / path).unlink(missing_ok=True)
    if not new.is_il2cpp:
        (root / "BepInEx/plugins/sptushonka/ConfigurationManager").rmdir()
        (root / "BepInEx/plugins/sptushonka").rmdir()
    write_files(root, new.program(new.installed))
    services.snapshot(root, "played a raid")
    before = capture(root)

    plan = services.plan_spt_undo(root)
    told = undo_by_service(root)

    assert (plan.available, plan.reason) == (False, told)
    assert "SPT 4" in told
    assert "SPT 5" in told
    assert not capture(root).differences(before)


# --- what an older sptmod did not record ------------------------------------------------------


@pytest.mark.parametrize("is_recorded", [True, False], ids=["recorded", "not-recorded-yet"])
def test_an_outside_update_after_an_older_setup_is_not_undone_halfway(
    game: Path, tmp_path: Path, *, is_recorded: bool
) -> None:
    """Nobody knows the .NET runtime and the loader of the version before, so they are named.

    Going back with those of the new version would leave a mixture.
    """
    series = SERIES_5_0
    record_before_spt5(game)
    update_outside(game, series, series.installed, series.newer)
    if is_recorded:
        files = {f"{PLUGINS}/Newcomer/plugin.dll": "MZ"}
        services.install_from_archive(game, mod_archive(tmp_path / "archives", "Newcomer", "1.0.0", files))
    before = _contents(game, tuple(path for path in series.program(series.newer) if not path.endswith(".exe")))

    plan = services.plan_spt_undo(game)
    told = undo_by_service(game)

    assert (plan.available, plan.reason) == (False, told)
    assert "version.dll" in told
    assert "dotnet/coreclr.dll" in told
    assert _contents(game, tuple(before)) == before
    assert services.status(game).spt_version == series.newer


# --- crashes ----------------------------------------------------------------------------------


@pytest.mark.parametrize("fault", [Fault.KILLED, Fault.REFUSED], ids=str)
@pytest.mark.parametrize("operation", ["update", "undo"])
def test_a_change_disturbed_at_any_step_ends_old_or_new(
    game: Path,
    tmp_path: Path,
    spt_release_source: SptReleaseSource,
    make_archive: MakeArchive,
    *,
    operation: str,
    fault: Fault,
) -> None:
    """The next operation finds the complete old or the complete new version, in the new places too."""
    series = SERIES_5_0
    files = {f"{PLUGINS}/Neighbour/plugin.dll": "MZ"}
    record_everything(game)
    services.install_from_archive(game, mod_archive(tmp_path / "archives", "Neighbour", "1.0.0", files))
    disturbed: Operation = services.revert_spt_update
    if operation == "undo":
        apply_release(spt_release_source, make_archive, game, series, series.newer)
    else:
        spt_release_source.offer(make_archive(series.release(series.newer), "zip"), version=series.newer)

        def _update(root: Path) -> object:
            """Put the newer version in place."""
            return services.apply_spt_release(root, series.newer)

        disturbed = _update

    def _next(root: Path) -> object:
        """Do what the player does next."""
        return services.disable_mod(root, "Neighbour")

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    scenario = Scenario(template=game, operation=disturbed, follow_up=_next, scratch=scratch)

    assert not problems_at_every_step(scenario, fault)
