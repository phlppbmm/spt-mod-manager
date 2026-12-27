"""What sptmod looks after in a folder of SPT 5, and that older folders stay as they are.

SPT 5 brings a .NET runtime, a second proxy DLL, a zip of Unity libraries and
renamed client files. All of it is part of SPT: it is recorded, never listed as
a mod, and what the first start generates around it is ignored. A folder of SPT
4 keeps its rules to the letter.
"""

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from fixture_types import MakeArchive
from fixtures_spt import SptReleaseSource
from game_sequences import PLUGINS, git, managed_files, mod_archive, write_files
from introduction import RefusedError, active_mods, adopt_one, call, is_plain, plan_return, return_to_setup, set_up
from modded_installations import reopen_folders
from spt_installation import (
    BOTH_LAYOUTS,
    FIRST_START_FILES,
    SERIES_4_1,
    SERIES_5_0,
    Series,
    apply_release,
    build_installation,
    record_before_spt5,
    start_spt5_once,
    undo_by_service,
    update_outside,
)
from sptmod.core import services
from sptmod.core.errors import ConflictError
from sptmod.core.game_dir import detect_layout, is_game_program_path, is_spt_own_path
from sptmod.core.repo import Repo

pytestmark = pytest.mark.timeout(90)

NEW_IN_SPT5 = {
    "version.dll",
    "dotnet/.version",
    "dotnet/coreclr.dll",
    "dotnet/System.Private.CoreLib.dll",
    "BepInEx/unity-libs/6000.5.7.zip",
}
SPT_CLIENT_FILES = {
    "BepInEx/plugins/sptushonka/SPTushonka.Core.dll",
    "BepInEx/plugins/sptushonka/ConfigurationManager/ConfigurationManager.dll",
    "BepInEx/patchers/sptushonka-prepatch.dll",
}
# The ignore file every managed folder of SPT 4 has. Any other text would be a
# change of its own in all of them.
RULES_OF_SPT4 = """\
*
!.gitignore
!/winhttp.dll
!/doorstop_config.ini
!/.doorstop_version
!/LICENSE-*.txt
!{runtime}/
!{runtime}/*
!{runtime}/SPT_Data/**
{runtime}/SPT_Data/**/cache/
{runtime}/SPT_Data/**/logs/
{runtime}/user/*
!{runtime}/user/mods/
!{runtime}/user/mods/**
!{runtime}/user/profiles/
!{runtime}/user/profiles/*.json
{runtime}/user/profiles/backups/
!BepInEx/
BepInEx/*
!BepInEx/core/
!BepInEx/core/**
!BepInEx/plugins/
!BepInEx/plugins/**
!BepInEx/config/
!BepInEx/config/**
!BepInEx/patchers/
!BepInEx/patchers/**
"""
# A way to make a folder one that cannot be recorded.
type _Spoil = Callable[[Path, str], None]
RECORDED_LATE = "snapshot: program files recorded"


@pytest.fixture(name="game")
def fixture_game(tmp_path: Path) -> Path:
    """An SPT 5 installation that was started once and is not set up yet."""
    root = build_installation(tmp_path / "game", SERIES_5_0)
    start_spt5_once(root)
    return root


def _recorded(root: Path) -> set[str]:
    """Return the files recorded in the newest state."""
    return set(git(root, "ls-files").splitlines())


def _install(root: Path, work: Path, name: str = "Newcomer") -> None:
    """Install a mod, the usual next operation of a player."""
    files = {f"{PLUGINS}/{name}/plugin.dll": "MZ"}
    services.install_from_archive(root, mod_archive(work / "archives", name, "1.0.0", files))


def _subjects(root: Path) -> list[str]:
    """Return the subjects of the history, newest first."""
    return [commit.subject for commit in services.history(root)]


@pytest.mark.parametrize(
    "marker", ["GameAssembly.dll", "BepInEx/core/BepInEx.Unity.IL2CPP.dll", "BepInEx/plugins/sptushonka/x.dll"]
)
def test_any_trace_of_the_il2cpp_client_makes_a_folder_one_of_spt5(tmp_path: Path, marker: str) -> None:
    """One of the three marks is enough, and without any the folder is an older one.

    No version is asked: the runtime folder has the name it has in 4.1.
    """
    write_files(tmp_path, {"SPT_Runtime/SPT.Server.exe": "MZ", "BepInEx/core/BepInEx.dll": "MZ"})
    assert not detect_layout(tmp_path).is_il2cpp

    write_files(tmp_path, {marker: "MZ"})

    assert detect_layout(tmp_path).is_il2cpp


def test_setup_records_all_of_spt5_and_lists_none_of_it_as_a_mod(game: Path) -> None:
    """Everything the release ships is recorded; what the first start made is not.

    The setup finds no mod although SPT's client files lie where mods do, and
    leaves nothing to record for the next operation.
    """
    result = set_up(game, adopt=True)

    recorded = _recorded(game)
    assert set(SERIES_5_0.program(SERIES_5_0.installed)) <= recorded
    assert recorded.isdisjoint(FIRST_START_FILES)
    assert "GameAssembly.dll" not in recorded
    assert (result.found, result.refused, active_mods(game)) == ([], {}, {})
    report = services.status(game)
    assert not (report.manual_mods or report.game_files_changed or report.other_untracked)


def test_a_folder_with_the_players_own_ignore_file_is_recorded_the_same_way(game: Path) -> None:
    """The built-in rules replace the ones of the player, those of SPT 5 included."""
    write_files(game, {".gitignore": "*.dll\n"})

    set_up(game, adopt=True)

    recorded = _recorded(game)
    assert recorded >= NEW_IN_SPT5 | SPT_CLIENT_FILES
    assert recorded.isdisjoint(FIRST_START_FILES)


@pytest.mark.parametrize("series", [*BOTH_LAYOUTS, pytest.param(SERIES_5_0, id="5.0-layout")])
def test_what_is_recorded_and_what_belongs_to_spt_agree(tmp_path: Path, series: Series) -> None:
    """The rules for recording and the set of SPT's files cover the same new places.

    A file recorded without belonging to SPT would block every operation, one
    that belongs to it without being recorded would be lost by an undo.
    """
    candidates = [
        *NEW_IN_SPT5,
        *FIRST_START_FILES,
        "VERSION.DLL",
        "nested/version.dll",
        "dotnet/shared/deep/x.dll",
        "nested/dotnet/x.dll",
        "BepInEx/unity-libs/deep/x.zip",
        "BepInEx/unity-libs/.zip",
    ]
    root = build_installation(tmp_path / "game", series)
    write_files(root, dict.fromkeys(candidates, "x"))
    layout = detect_layout(root)

    visible = set(Repo.init(layout).untracked_under(Path(".")))

    assert {path for path in candidates if Path(path) in visible} == {
        path for path in candidates if is_game_program_path(Path(path), layout)
    }
    assert (Path("version.dll") in visible) is series.is_il2cpp


@pytest.mark.parametrize(
    ("entry", "is_own"),
    [
        pytest.param("BepInEx/plugins/spt/spt-core.dll", True, id="plugin-4"),
        pytest.param("BepInEx/patchers/spt-prepatch.dll", True, id="patcher-4"),
        pytest.param("BepInEx/plugins/SPTushonka/x.dll", True, id="plugin-5-other-spelling"),
        pytest.param("BepInEx/patchers/sptushonka-prepatch.dll", True, id="patcher-5"),
        pytest.param("BepInEx/plugins/sptushonka-addon/x.dll", False, id="similar-name"),
    ],
)
def test_the_client_files_of_both_generations_are_spts_own(entry: str, is_own: bool) -> None:
    """The names alone decide, so no folder ever offers them as mods."""
    assert is_spt_own_path(Path(entry)) is is_own


def test_an_operation_in_a_folder_of_spt5_records_nothing_but_itself(game: Path, tmp_path: Path) -> None:
    """After the setup, and after another start of the game, only the mod is new."""
    set_up(game, adopt=True)
    before = _subjects(game)
    write_files(game, {"BepInEx/unity-libs/UnityEngine.UI.dll": "unpacked", "BepInEx/LogOutput.log": "more"})

    _install(game, tmp_path)

    assert _subjects(game) == ["mod: Newcomer 1.0.0", *before]


@pytest.mark.parametrize("series", BOTH_LAYOUTS)
def test_a_managed_folder_of_spt4_gets_no_change_of_its_own(tmp_path: Path, series: Series) -> None:
    """The next operation finds nothing new, also not in files named like those of SPT 5.

    The player's own ``version.dll`` and ``dotnet`` stay ignored, byte for byte
    as they are, and the ignore file is the one from before.
    """
    root = build_installation(tmp_path / "game", series)
    own = {"version.dll": "a mod loader", "dotnet/mine.dll": "mine", "BepInEx/unity-libs/1.zip": "mine"}
    write_files(root, own)
    set_up(root, adopt=True)
    before = _subjects(root)
    assert (root / ".gitignore").read_text(encoding="utf-8") == RULES_OF_SPT4.format(runtime=series.runtime)
    report = services.status(root)
    assert not (report.game_files_changed or report.other_untracked or report.manual_mods)

    _install(root, tmp_path)

    assert _subjects(root) == ["mod: Newcomer 1.0.0", *before]
    assert (root / ".gitignore").read_text(encoding="utf-8") == RULES_OF_SPT4.format(runtime=series.runtime)
    assert _recorded(root).isdisjoint(own)
    assert {path: (root / path).read_text(encoding="utf-8") for path in own} == own


def _link(root: Path, folder: str) -> None:
    """Keep ``folder`` somewhere else, with a link in its place."""
    (root / folder).rename(root.parent / "elsewhere")
    (root / folder).symlink_to(root.parent / "elsewhere")


def _give_a_history(root: Path, folder: str) -> None:
    """Let ``folder`` keep a history of its own."""
    write_files(root, {f"{folder}/.git/HEAD": "ref: refs/heads/main\n"})


def _close(root: Path, folder: str) -> None:
    """Let nobody look into a folder below ``folder``."""
    (root / folder / "closed").mkdir()
    (root / folder / "closed").chmod(0)


@pytest.mark.parametrize("spoil", [_link, _give_a_history, _close])
@pytest.mark.parametrize("folder", ["dotnet", "BepInEx/unity-libs"])
def test_setup_refuses_a_new_folder_of_spt5_it_cannot_record(game: Path, folder: str, spoil: _Spoil) -> None:
    """The folders SPT 5 added have to be plain folders like the others of SPT.

    The refusal names the folder and leaves no trace.
    """
    spoil(game, folder)

    with pytest.raises(RefusedError) as refusal:
        set_up(game, adopt=True)
    reopen_folders(game)

    assert folder in str(refusal.value)
    assert not os.path.lexists(game / ".git")


@pytest.mark.parametrize("folder", ["dotnet", "BepInEx/unity-libs"])
def test_setup_of_spt4_does_not_look_at_folders_only_spt5_has(tmp_path: Path, folder: str) -> None:
    """A linked folder of the player that merely has such a name is no reason to refuse."""
    root = build_installation(tmp_path / "game", SERIES_4_1)
    write_files(root, {f"{folder}/mine.dll": "mine"})
    _link(root, folder)

    set_up(root, adopt=True)

    assert (root / folder).is_symlink()


def test_a_folder_an_older_version_set_up_is_completed(game: Path, tmp_path: Path) -> None:
    """The next operation records what was missing and forgets the mods that were none.

    The files are recorded as having been there all along, not as an update of
    SPT, and nothing on the disk changes.
    """
    adopted = record_before_spt5(game)
    assert _recorded(game).isdisjoint(NEW_IN_SPT5)
    before = managed_files(game)

    report = services.status(game)
    assert {Path(path) for path in NEW_IN_SPT5} <= set(report.game_files_changed)
    assert not (report.manual_mods or report.other_untracked or report.other_modified)
    _install(game, tmp_path)

    assert _recorded(game) >= NEW_IN_SPT5 | SPT_CLIENT_FILES
    assert _subjects(game)[:2] == ["mod: Newcomer 1.0.0", RECORDED_LATE]
    assert [mod.name for mod in services.list_mods(game, include_all=True)] == ["Newcomer"]
    after = managed_files(game)
    assert {path: after[path] for path in before if path != ".gitignore"} == {
        path: content for path, content in before.items() if path != ".gitignore"
    }
    for name in adopted:
        for operation in ("remove_mod", "disable_mod"):
            with pytest.raises(RefusedError) as refusal:
                call(operation, {"path": str(game), "name": name})
            assert refusal.value.code == "MOD_NOT_FOUND"
    for path in ("BepInEx/plugins/sptushonka", "BepInEx/patchers/sptushonka-prepatch.dll"):
        with pytest.raises(RefusedError) as refusal:
            adopt_one(game, path)
        assert is_plain(str(refusal.value))


def test_changed_client_files_an_older_version_adopted_count_as_spts(game: Path) -> None:
    """Ownership agrees with the list: a file of a mod that was none is a file of SPT."""
    record_before_spt5(game)
    write_files(game, dict.fromkeys(SPT_CLIENT_FILES, "of a newer SPT"))

    report = services.status(game)

    assert {Path(path) for path in SPT_CLIENT_FILES} <= set(report.game_files_changed)
    assert not (report.modified_mod_settings or report.other_modified)


def test_an_earlier_update_an_older_version_recorded_is_not_undone(game: Path, tmp_path: Path) -> None:
    """The state before it never held the loader and the .NET runtime, so they are named.

    They are the same here, but nothing recorded says so: usually an update
    brings its own, and going back would mix two versions.
    """
    record_before_spt5(game)
    rules = (game / ".gitignore").read_bytes()
    kept = {path: (game / path).read_bytes() for path in NEW_IN_SPT5}
    update_outside(game, SERIES_5_0, SERIES_5_0.installed, SERIES_5_0.newer)
    for path, content in kept.items():
        (game / path).write_bytes(content)
    git(game, "add", "-A")
    git(game, "commit", "--quiet", "-m", "snapshot: game files updated")
    assert (game / ".gitignore").read_bytes() == rules

    _install(game, tmp_path)

    plan = services.plan_spt_undo(game)
    assert not plan.available
    assert "version.dll" in plan.reason


def test_going_back_to_a_setup_that_missed_files_of_spt5_keeps_them(game: Path, tmp_path: Path) -> None:
    """The recorded state knows nothing about them, so they were not absent then.

    Without them the game would not start any more.
    """
    record_before_spt5(game)
    before = managed_files(game)
    _install(game, tmp_path)
    plan = plan_return(game)
    assert (plan.going, plan.coming_back) == (["Newcomer"], [])

    return_to_setup(game)

    after = managed_files(game)
    assert {path for path, entry in before.items() if path != ".gitignore" and entry != after.get(path)} == set()


def test_going_back_to_a_setup_with_spt4_takes_spt5_away(tmp_path: Path) -> None:
    """Files that came with an update to SPT 5 were not there at setup, so they go."""
    root = build_installation(tmp_path / "game", SERIES_4_1)
    set_up(root, adopt=True)
    for path in SERIES_4_1.program(SERIES_4_1.installed):
        (root / path).unlink()
    write_files(root, SERIES_5_0.program(SERIES_5_0.installed))
    _install(root, tmp_path)
    assert "snapshot: game files updated" in _subjects(root)

    return_to_setup(root)

    assert not any((root / path).exists() for path in NEW_IN_SPT5 | SPT_CLIENT_FILES)
    assert (root / "BepInEx/plugins/spt/spt-core.dll").is_file()


def _switch_off(root: Path, name: str, state: str) -> None:
    """Take a part of SPT out the way a version did that had adopted it as a mod."""
    git(root, "rm", "-r", "--quiet", "--", f"BepInEx/plugins/{name}")
    git(root, "commit", "--quiet", "-m", f"mod: {name} {state}\n\nMod: {name}\nMod-State: {state}")


@pytest.mark.parametrize("state", ["disabled", "removed"])
def test_a_switched_off_part_of_spt_stops_operations_until_the_return_to_setup(
    game: Path, tmp_path: Path, state: str
) -> None:
    """Without its own plugins SPT cannot work, and no list shows them any more.

    Looking still works, an operation says what to do and changes nothing, and
    after the return to the setup everything is back and mods install again,
    also when a later SPT comes without that part.
    """
    record_before_spt5(game)
    before = managed_files(game)
    _switch_off(game, "sptushonka", state)
    (game / PLUGINS / "sptushonka").mkdir(parents=True, exist_ok=True)
    assert services.list_mods(game, include_all=True) == []
    services.status(game)
    recorded = _subjects(game)

    with pytest.raises(ConflictError, match="switched off") as refusal:
        _install(game, tmp_path)

    assert is_plain(str(refusal.value))
    assert _subjects(game) == recorded
    return_to_setup(game)
    after = managed_files(game)
    assert {path for path, entry in before.items() if path != ".gitignore" and entry != after.get(path)} == set()
    _install(game, tmp_path)
    for path in SPT_CLIENT_FILES:
        (game / path).unlink()
    _install(game, tmp_path, "Another")
    assert [mod.name for mod in services.list_mods(game)] == ["Another", "Newcomer"]


def test_a_switched_off_part_of_spt_the_player_put_back_stops_nothing(game: Path, tmp_path: Path) -> None:
    """Copying the files from the release is as good a way to get them back."""
    record_before_spt5(game)
    files = {path: (game / path).read_bytes() for path in SPT_CLIENT_FILES}
    _switch_off(game, "sptushonka", "disabled")
    write_files(game, dict(files))

    _install(game, tmp_path)

    assert _recorded(game) >= SPT_CLIENT_FILES


def _program(root: Path) -> dict[str, bytes]:
    """Return the files of SPT in the folder, whatever version each is of."""
    layout = detect_layout(root)
    files = managed_files(root).items()
    return {path: content for path, (content, _) in files if is_game_program_path(Path(path), layout)}


def _is_refused(root: Path) -> bool:
    """Return whether going back to the setup is refused, the plan saying the same as the attempt.

    The reason names the version to change back to, and nothing is changed.
    """
    before, recorded = managed_files(root), _subjects(root)
    plan = plan_return(root)
    if plan.available:
        return False
    with pytest.raises(RefusedError) as refusal:
        return_to_setup(root)
    assert str(refusal.value) == plan.reason
    assert is_plain(plan.reason) and SERIES_5_0.installed in plan.reason
    assert (managed_files(root), _subjects(root)) == (before, recorded)
    return True


def test_a_setup_that_missed_files_is_not_mixed_with_an_update_by_sptmod(
    game: Path, spt_release_source: SptReleaseSource, make_archive: MakeArchive
) -> None:
    """The loader of the new version would stay with the server of the old one.

    Undoing the update first brings both back, and then the return works.
    """
    record_before_spt5(game)
    before = _program(game)
    apply_release(spt_release_source, make_archive, game, SERIES_5_0, SERIES_5_0.newer)

    assert _is_refused(game)

    assert undo_by_service(game) == f"went back to {SERIES_5_0.installed}"
    return_to_setup(game)
    assert _program(game) == before


@pytest.mark.parametrize("is_recorded", [False, True], ids=["not-noticed-yet", "recorded"])
def test_a_setup_that_missed_files_is_not_mixed_with_an_update_from_outside(
    game: Path, tmp_path: Path, spt_release_source: SptReleaseSource, make_archive: MakeArchive, is_recorded: bool
) -> None:
    """Nobody recorded the loader of the old version, so it cannot come back by itself.

    With the old version put in place again it is there, and the return works.
    """
    record_before_spt5(game)
    before = _program(game)
    update_outside(game, SERIES_5_0, SERIES_5_0.installed, SERIES_5_0.newer)
    if is_recorded:
        _install(game, tmp_path)

    assert _is_refused(game)

    apply_release(spt_release_source, make_archive, game, SERIES_5_0, SERIES_5_0.installed)
    return_to_setup(game)
    assert _program(game) == before


def test_settings_and_mods_are_no_change_of_spt_for_a_setup_that_missed_files(game: Path, tmp_path: Path) -> None:
    """Edited settings, a deleted library and a mod over a file of SPT are taken back as ever."""
    record_before_spt5(game)
    before = _program(game)
    write_files(game, {SERIES_5_0.core_config: "edited"})
    (game / "BepInEx/core/Il2CppInterop.Runtime.dll").unlink()
    over = mod_archive(tmp_path / "archives", "Over", "1.0.0", {f"{PLUGINS}/sptushonka/SPTushonka.Core.dll": "MZ"})
    services.install_from_archive(game, over, force=True)

    assert not _is_refused(game)

    return_to_setup(game)
    assert _program(game) == before


def test_a_setup_that_knew_spt5_comes_back_without_what_was_missing_then(
    game: Path, spt_release_source: SptReleaseSource, make_archive: MakeArchive
) -> None:
    """An antivirus program had deleted a file before the setup, so it was not there.

    The update brought it; left in place it would be a file of another version.
    """
    (game / "version.dll").unlink()
    set_up(game, adopt=True)
    before = _program(game)
    apply_release(spt_release_source, make_archive, game, SERIES_5_0, SERIES_5_0.newer)
    assert (game / "version.dll").exists()

    return_to_setup(game)

    assert _program(game) == before
