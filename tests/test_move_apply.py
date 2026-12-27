"""Moving profiles and mods into a new installation, repeating it and taking it back."""

import shutil
import subprocess
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from fault_injection import Fault, Scenario, problems_after_every_step
from fixture_types import MakeArchive
from fixtures_spt import SptReleaseSource
from game_sequences import write_files
from introduction import is_plain
from link_forge import links
from moving import BOTH, FITS_NEW, NEW, ONLY_OLD, PLAYED, STARTED, Moving, mod_files, profile_text, set_up_old
from new_installations import SPT, fingerprint, make_game, offer_release
from spt_installation import SERIES_4_0, SERIES_4_1, Series
from sptmod.core import game_dir, services
from sptmod.core.errors import (
    CatalogUnavailableError,
    DirtyTreeError,
    ForgeUnavailableError,
    GameRunningError,
    InvalidPathError,
    ModFileWriteError,
    SptmodError,
)
from sptmod.core.forge.catalog import NoCompatibleVersionError
from sptmod.core.moves import load_move

pytestmark = pytest.mark.timeout(120)


def _created(folder: Path, source: SptReleaseSource, make_archive: MakeArchive) -> Path:
    offer_release(source, make_archive)
    return services.create_new_installation(make_game(folder / "live"), folder / "created", SPT).game_dir


@pytest.mark.parametrize("series", [SERIES_4_0, SERIES_4_1], ids=["from-4.0", "from-4.1"])
@pytest.mark.parametrize("is_created", [False, True], ids=["installer", "created"])
def test_profiles_and_mods_arrive_and_can_be_taken_back(
    moving: Moving,
    spt_release_source: SptReleaseSource,
    make_archive: MakeArchive,
    series: Series,
    is_created: bool,
) -> None:
    """The profile arrives byte for byte, the mod in the version for the new SPT.

    Setup: both folder layouts of SPT 4 as source, and as target a folder set
    up after the official installer and one sptmod created itself. Going back
    to the state at setup leaves the new folder as it was; the old one never
    changes.
    """
    moving = replace(moving, old=set_up_old(moving.old.parent / "older", series), series=series)
    if is_created:
        moving = replace(moving, new=_created(moving.old.parent, spt_release_source, make_archive))
    listing = moving.list_mod(1, "First", *BOTH)
    moving.play_with(listing)
    before = fingerprint(moving.old)

    result = moving.apply(listing, profiles=(PLAYED,))

    assert (result.profiles, result.profiles_kept, result.backups, result.failed) == ([PLAYED], [], [], [])
    assert result.mods == [services.MovedMod("First", 1, "2.0.0")]
    assert moving.profile(moving.new, PLAYED).read_bytes() == moving.profile(moving.old, PLAYED).read_bytes()
    assert moving.mods() == {"First": "2.0.0"}
    assert services.status(moving.new) == services.StatusReport(spt_version="5.0.0")
    assert "snapshot: profiles moved from SPT" in " ".join(commit.subject for commit in services.history(moving.new))
    services.restore_setup(moving.new)
    assert not moving.profile(moving.new, PLAYED).exists()
    assert not (moving.new / "BepInEx/plugins/First").exists()
    assert fingerprint(moving.old) == before


def test_a_moved_mod_can_be_removed_like_any_other(moving: Moving) -> None:
    """The usual ways to undo an installation work, and the mod waits again."""
    listing = moving.list_mod(1, "First", *BOTH)
    moving.play_with(listing)
    moving.apply(listing)

    services.remove_mod(moving.new, "First")

    assert moving.mods() == {}
    assert moving.waiting() == {"First": "ready"}


def test_a_profile_with_other_content_stays_unless_it_may_be_replaced(moving: Moving) -> None:
    """Without permission nothing happens to it; with it the present one is kept as a copy.

    A profile that arrived is skipped the next time, also in the list of the
    ones that may be replaced.
    """
    moving.write_profile(moving.new, PLAYED, profile_text("Newer"))

    left = moving.apply(profiles=(PLAYED,), replace=())
    replaced = moving.apply(profiles=(PLAYED,), replace=(PLAYED,))
    again = moving.apply(profiles=(PLAYED,), replace=(PLAYED,))

    assert (left.profiles, left.profiles_kept, left.backups) == ([], [PLAYED], [])
    assert (replaced.profiles, replaced.profiles_kept) == ([PLAYED], [])
    assert moving.profile(moving.new, PLAYED).read_bytes() == moving.profile(moving.old, PLAYED).read_bytes()
    (backup,) = replaced.backups
    assert backup.is_relative_to(f"{NEW.runtime}/user/profiles/backups")
    assert (moving.new / backup).read_text(encoding="utf-8") == profile_text("Newer")
    assert (again.profiles, again.backups) == ([PLAYED], [])


def test_a_refused_write_leaves_every_profile_as_it_was(moving: Moving) -> None:
    """The profiles go together or not at all, and no copy of a change that did not happen stays."""
    moving.write_profile(moving.old, STARTED, profile_text("Second"))
    moving.write_profile(moving.new, PLAYED, profile_text("Newer"))
    folder = moving.profile(moving.new, PLAYED).parent
    (folder / "backups").mkdir()
    folder.chmod(0o555)
    try:
        with pytest.raises(ModFileWriteError):
            moving.apply(profiles=(PLAYED, STARTED), replace=(PLAYED,))
    finally:
        folder.chmod(0o755)

    assert moving.profile(moving.new, PLAYED).read_text(encoding="utf-8") == profile_text("Newer")
    assert not moving.profile(moving.new, STARTED).exists()
    assert not list((folder / "backups").iterdir())


def test_a_stop_while_tidying_up_keeps_the_copy_of_a_replaced_profile(
    moving: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The replacement is complete by then, so the copy is all the player has left of the other state."""
    moving.write_profile(moving.new, PLAYED, profile_text("Newer"))
    file = moving.profile(moving.new, PLAYED)
    run: Callable[..., Any] = subprocess.run

    def stop(command: list[str], *args: Any, check: bool = False, **kwargs: Any) -> Any:
        if "gc" in command and file.read_text(encoding="utf-8") == profile_text():
            raise KeyboardInterrupt
        return run(command, *args, check=check, **kwargs)

    monkeypatch.setattr(subprocess, "run", stop)
    with pytest.raises(KeyboardInterrupt):
        moving.apply(profiles=(PLAYED,), replace=(PLAYED,))

    assert file.read_text(encoding="utf-8") == profile_text()
    (copy,) = moving.new.rglob(f"backups/*/{PLAYED}.json")
    assert copy.read_text(encoding="utf-8") == profile_text("Newer")


def test_a_killed_move_of_profiles_is_completed_by_the_next_call(moving: Moving) -> None:
    """Killed at any step, the same call ends with every profile complete and a copy of the replaced one."""
    moving.write_profile(moving.old, STARTED, profile_text("Second"))
    moving.write_profile(moving.new, PLAYED, profile_text("Newer"))

    def move(root: Path) -> services.MoveResult:
        return replace(moving, new=root).apply(profiles=(PLAYED, STARTED), replace=(PLAYED,))

    def judge(root: Path, _: int) -> list[str]:
        result = move(root)
        there = replace(moving, new=root)
        wrong = [
            name
            for name in (PLAYED, STARTED)
            if there.profile(root, name).read_bytes() != moving.profile(moving.old, name).read_bytes()
        ]
        copies = [file.read_text(encoding="utf-8") for file in root.rglob(f"backups/*/{PLAYED}.json")]
        if set(copies) != {profile_text("Newer")}:
            wrong.append(f"copies {copies}")
        if result.profiles != [PLAYED, STARTED] or services.status(root).modified_profiles:
            wrong.append("not settled")
        return wrong

    scenario = Scenario(moving.new, move, move, moving.old.parent / "scratch")
    assert not problems_after_every_step(scenario, Fault.KILLED, judge)


def test_a_move_stopped_between_two_mods_goes_on(moving: Moving) -> None:
    """What arrived is not downloaded again, and the progress names which mod of how many it is."""
    listings = [moving.list_mod(number, name) for number, name in ((1, "First"), (2, "Second"))]
    routes = [
        moving.forge.publish(listing, "2.0.0", mod_files(listing.name, "2.0.0"), spt=FITS_NEW) for listing in listings
    ]
    moving.play_with(*listings)
    reports: list[tuple[str, int, str]] = []

    def stop(step: str, percent: int, message: str) -> None:
        reports.append((step, percent, message))
        if "(2 of 2)" in message:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        services.apply_move(moving.new, moving.old, [PLAYED], [1, 2], progress=stop, client=moving.forge.client)
    assert moving.mods() == {"First": "2.0.0"}
    assert moving.waiting() == {"Second": "ready"}

    result = moving.apply(*listings, profiles=(PLAYED,))

    assert [mod.name for mod in result.mods] == ["First", "Second"]
    assert [route.call_count for route in routes] == [1, 1]
    assert reports[0][:2] == ("profiles", 0)
    assert {step for step, _, _ in reports[1:]} == {"mods"}
    percents = [percent for _, percent, _ in reports[1:]]
    assert percents == sorted(percents)
    assert percents[-1] == 50


def test_a_mod_that_fails_does_not_stop_the_others(moving: Moving) -> None:
    """The reason is reported, nothing is claimed about the mod, and it waits for another try."""
    broken, alone, good = (moving.list_mod(number, name) for number, name in ((1, "Broken"), (2, "Old"), (3, "Good")))
    route = moving.forge.publish(broken, "2.0.0", mod_files("Broken", "2.0.0"), spt=FITS_NEW)
    moving.forge.publish(alone, "1.0.0", mod_files("Old", "1.0.0"))
    moving.forge.publish(good, "2.0.0", mod_files("Good", "2.0.0"), spt=FITS_NEW)
    route.mock(return_value=httpx.Response(200, content=b"no archive"))
    moving.play_with(broken, alone, good)

    result = moving.apply(broken, alone, good)

    assert [mod.name for mod in result.mods] == ["Good"]
    assert [(failure.name, failure.forge_id) for failure in result.failed] == [("Broken", 1), ("Old", 2)]
    assert all(is_plain(failure.reason) for failure in result.failed)
    assert moving.waiting() == {"Broken": "ready", "Old": "waiting"}


def test_a_forge_out_of_reach_ends_the_move(moving: Moving, respx_router: respx.MockRouter) -> None:
    """Every other mod would only wait for the same answer. What is there stays, and the same call goes on."""
    listings = [moving.list_mod(number, f"Mod{number}", *ONLY_OLD) for number in (1, 2, 3)]
    routes = [
        moving.forge.publish(listing, "2.0.0", mod_files(listing.name, "2.0.0"), spt=FITS_NEW)
        for listing in listings
    ]
    working = routes[1].return_value
    routes[1].mock(side_effect=httpx.ConnectError("no network"))
    ping = respx_router.get(url__regex=r".*/ping").mock(side_effect=httpx.ConnectError("no network"))
    moving.play_with(*listings)

    with pytest.raises(ForgeUnavailableError):
        moving.apply(*listings)
    after = moving.mods()
    routes[1].mock(return_value=working)

    assert (after, routes[2].call_count, ping.call_count) == ({"Mod1": "2.0.0"}, 0, 1)
    assert [mod.name for mod in moving.apply(*listings).mods] == ["Mod1", "Mod2", "Mod3"]


def test_a_file_out_of_reach_stops_only_its_mod(moving: Moving, respx_router: respx.MockRouter) -> None:
    """Mods are kept in many places, and one of them can be down while the Forge answers."""
    lost, good = (moving.list_mod(number, name) for number, name in ((1, "Lost"), (2, "Good")))
    route = moving.forge.publish(lost, "2.0.0", {}, spt=FITS_NEW)
    moving.forge.publish(good, "2.0.0", mod_files("Good", "2.0.0"), spt=FITS_NEW)
    route.mock(side_effect=httpx.ConnectError("no such host"))
    respx_router.get(url__regex=r".*/ping").mock(return_value=httpx.Response(200))
    moving.play_with(lost, good)

    result = moving.apply(lost, good)

    assert ([mod.name for mod in result.mods], [failure.name for failure in result.failed]) == (["Good"], ["Lost"])


def test_a_mod_that_cannot_be_written_does_not_stop_the_others(moving: Moving) -> None:
    """Its folder is where another file is, which only concerns this mod."""
    blocked, good = (moving.list_mod(number, name, *BOTH) for number, name in ((1, "Blocked"), (2, "Good")))
    first = moving.list_mod(3, "First")
    moving.forge.publish(first, "2.0.0", {**mod_files("First", "2.0.0"), "BepInEx/plugins/Blocked": "x"}, spt=FITS_NEW)
    moving.play_with(first, blocked, good)

    result = moving.apply(first, blocked, good)

    assert ([mod.name for mod in result.mods], [failure.name for failure in result.failed]) == (
        ["First", "Good"],
        ["Blocked"],
    )


def test_a_mod_whose_need_arrived_and_which_failed_itself_is_a_failure(moving: Moving) -> None:
    """What it needs stays installed; the mod itself is not reported as moved."""
    library = moving.list_mod(9, "Library", ("2.0.0", FITS_NEW))
    first = moving.list_mod(1, "First", needs=[library])
    moving.forge.publish(first, "2.0.0", {}, spt=FITS_NEW)
    moving.play_with(first)

    result = moving.apply(first)

    assert (result.mods, [failure.name for failure in result.failed]) == ([], ["First"])
    assert moving.mods() == {"Library": "2.0.0"}


def test_files_nobody_manages_end_the_move(moving: Moving) -> None:
    """They stand in the way of every mod, so none is tried; what came before stays.

    Setup: the file appears while the second archive of one installation is
    downloaded, then it is there from the start.
    """
    library = moving.list_mod(9, "Library", ("2.0.0", FITS_NEW))
    first = moving.list_mod(1, "First", needs=[library])
    second = moving.list_mod(2, "Second", *BOTH)
    route = moving.forge.publish(first, "2.0.0", mod_files("First", "2.0.0"), spt=FITS_NEW)

    published = route.return_value
    assert published is not None

    def put_there(_: httpx.Request) -> httpx.Response:
        write_files(moving.new, {"BepInEx/plugins/Hand/made.dll": "MZ"})
        return httpx.Response(200, content=published.content)

    route.mock(side_effect=put_there)
    moving.play_with(first, second)

    for profiles in ((), (PLAYED,), ()):
        with pytest.raises(DirtyTreeError):
            moving.apply(first, second, profiles=profiles)

    assert moving.mods() == {"Library": "2.0.0"}
    assert moving.waiting() == {"First": "ready", "Second": "ready"}


def test_a_mod_that_was_ported_comes_along_later(moving: Moving) -> None:
    """The record says what is missing, also after the old folder is gone and with one call per mod.

    Setup: three active mods and one that is switched off, which nobody waits
    for. The first call moves the profile only.
    """
    ready, late, off, homemade = (
        moving.list_mod(1, "Ready", *BOTH),
        moving.list_mod(2, "Late", *ONLY_OLD),
        moving.list_mod(3, "Off", *BOTH),
        moving.list_mod(4, "Homemade", *ONLY_OLD),
    )
    moving.play_with(ready, late, off)
    moving.play_with(homemade, is_linked=False)
    services.disable_mod(moving.old, "Off")

    moving.apply(profiles=(PLAYED,))
    first = moving.waiting()
    moving.apply(ready)
    second = moving.waiting()
    moving.port(late)
    third = moving.waiting()
    moving.apply(late)
    shutil.move(moving.old, moving.old.parent / "gone")

    assert first == {"Homemade": "unlinked", "Late": "waiting", "Ready": "ready"}
    assert second == {"Homemade": "unlinked", "Late": "waiting"}
    assert third == {"Homemade": "unlinked", "Late": "ready"}
    waiting = services.list_waiting_mods(moving.new)
    assert (waiting.source, waiting.source_version, waiting.checked) == (moving.old, "4.1.7", True)
    assert [mod.names for mod in waiting.mods] == [["Homemade"]]


def test_an_unlinked_mod_is_taken_by_the_id_the_player_chose(moving: Moving) -> None:
    """The choice is remembered beside the mod sets and never in the old folder.

    Setup: the Forge has two mods of that name. The first choice cannot be
    installed, so the mod still waits, now as that one; the second one can.
    """
    old, fitting = moving.list_mod(1, "Twin", *ONLY_OLD), moving.list_mod(2, "Twin", *BOTH)
    moving.play_with(old, is_linked=False)
    before = fingerprint(moving.old)

    failed = moving.apply(old)
    waiting = moving.waiting()
    planned = [(mod.forge_id, mod.state) for mod in moving.plan().mods]
    both = moving.apply(old, fitting)

    assert [failure.forge_id for failure in failed.failed] == [1]
    assert waiting == {"Twin": "waiting"}
    assert planned == [(1, "waiting")]
    assert [mod.forge_id for mod in both.mods] == [2]
    assert moving.states() == {"Twin": "waiting"}
    assert [mod.names for mod in services.list_waiting_mods(moving.new).mods] == [["Twin"]]
    moving.apply(fitting)
    record = load_move(moving.store, moving.new)
    assert record is not None
    assert [mod.forge_id for mod in record.mods] == [2]
    assert moving.waiting() == {}
    assert links(moving.old) == {"Twin": ""}
    assert fingerprint(moving.old) == before


def test_a_mod_the_player_looked_up_is_installed(moving: Moving) -> None:
    """Nothing suggested it, so only the mod itself is installed and the unlinked one keeps waiting."""
    homemade, other = moving.list_mod(1, "Homemade", *ONLY_OLD), moving.list_mod(2, "Successor", *BOTH)
    moving.play_with(homemade, is_linked=False)

    result = moving.apply(other)

    assert result.mods == [services.MovedMod("Successor", 2, "2.0.0")]
    assert moving.waiting() == {"Homemade": "unlinked"}


def test_another_old_installation_replaces_the_record(moving: Moving) -> None:
    """The record is about the installation the player moved from last."""
    listing = moving.list_mod(1, "First", *BOTH)
    moving.play_with(listing)
    moving.apply()
    other = set_up_old(moving.old.parent / "other", SERIES_4_1)

    services.apply_move(moving.new, other, client=moving.forge.client)

    assert services.list_waiting_mods(moving.new) == services.WaitingMods(other, "4.1.0")


def _half_written(moving: Moving) -> None:
    moving.write_profile(moving.old, STARTED, profile_text()[:40])


def _named_wrongly(moving: Moving) -> None:
    moving.write_profile(moving.old, "copy", profile_text())


def _nothing(moving: Moving) -> None:
    del moving


@pytest.mark.parametrize(
    ("prepare", "profiles", "mods", "expected"),
    [
        pytest.param(_nothing, (STARTED,), (), InvalidPathError, id="no-such-profile"),
        pytest.param(_named_wrongly, ("copy",), (), InvalidPathError, id="no-profile-id"),
        pytest.param(_nothing, ("../../x",), (), InvalidPathError, id="path"),
        pytest.param(_half_written, (STARTED,), (), InvalidPathError, id="half-written"),
        pytest.param(_nothing, (), (404,), NoCompatibleVersionError, id="unknown-mod"),
    ],
)
def test_a_wrong_choice_is_refused_before_anything_changes(
    moving: Moving,
    prepare: Callable[[Moving], None],
    profiles: tuple[str, ...],
    mods: tuple[int, ...],
    expected: type[SptmodError],
) -> None:
    """The right part of the choice is not carried out either, and nothing is remembered."""
    prepare(moving)
    moving.sync()
    before = fingerprint(moving.new)

    with pytest.raises(expected, match="Nothing was changed"):
        moving.apply(*mods, profiles=(PLAYED, *profiles))

    assert fingerprint(moving.new) == before
    assert not moving.store.exists()


def test_a_choice_without_a_readable_mod_list_is_refused(moving: Moving) -> None:
    """Nobody can say whether there is such a mod."""
    moving.forge.db_path.write_bytes(b"x" * 999)

    with pytest.raises(CatalogUnavailableError):
        moving.apply(1)

    assert not moving.store.exists()


def test_nothing_moves_while_the_game_runs(moving: Moving, monkeypatch: pytest.MonkeyPatch) -> None:
    """The server would write its own state of the profiles over the moved ones."""
    monkeypatch.setattr(game_dir, "running_game_processes", lambda: ["SPT.Server.Linux"])

    with pytest.raises(GameRunningError):
        moving.apply(profiles=(PLAYED,))

    assert not moving.store.exists()


def test_a_move_that_cannot_be_remembered_does_not_start(moving: Moving, tmp_path: Path) -> None:
    """Otherwise nobody could say later what is still missing."""
    folder = tmp_path / "closed"
    folder.mkdir()
    folder.chmod(0o555)

    with pytest.raises(ModFileWriteError, match="nothing was moved"):
        services.apply_move(moving.new, moving.old, [PLAYED], store_path=folder / "moves.json")

    assert not moving.profile(moving.new, PLAYED).exists()


def test_what_the_launcher_and_the_mods_have_to_say_is_passed_on(moving: Moving) -> None:
    """The settings of the launcher are carried over, for the new folder.

    Setup: the settings name another folder, and the archive of the mod ships
    settings, which an installation never takes over.
    """
    settings = f"{moving.series.runtime}/user/Launcher/LauncherSettings.json"
    write_files(moving.old, {settings: '{"GamePath": "/somewhere/else", "EnableGamePath": true}'})
    listing = moving.list_mod(1, "First")
    files = {**mod_files("First", "2.0.0"), "BepInEx/config/com.acme.first.cfg": "[A]"}
    moving.forge.publish(listing, "2.0.0", files, spt=FITS_NEW)
    moving.play_with(listing)

    result = moving.apply(listing)

    assert (moving.new / settings).is_file()
    assert "/somewhere/else" not in (moving.new / settings).read_text(encoding="utf-8")
    assert "com.acme.first.cfg" in " ".join(result.messages)
    assert [mod.name for mod in result.mods] == ["First"]
