"""Creating a complete SPT installation from the player's own game.

The game is a small synthetic one and the release comes from a mocked source.
What counts is the folder at the end, that the game was only read, and that a
creation stopped anywhere goes on when it is called again.
"""

import errno
import fcntl
import json
import os
import shutil
import subprocess
import zipfile
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import NamedTuple

import httpx
import pytest

from fault_injection import Fault, Scenario, problems_after_every_step
from fixture_types import MakeArchive
from fixtures_spt import SptReleaseSource
from new_installations import (
    BUILD,
    NEWER_BUILD,
    OLDER_BUILD,
    SERVER,
    SPT,
    contents,
    fingerprint,
    finished_installation,
    make_game,
    offer_release,
    release_files,
    unresolved,
)
from sptmod.core import game_dir, services
from sptmod.core.errors import (
    ClientBuildMismatchError,
    ConflictError,
    GameRunningError,
    GitMissingError,
    InstallationCancelledError,
    InstallationFailedError,
    InstallationTargetError,
    LiveClientError,
    NotAGameDirError,
    OperationInProgressError,
    SptmodError,
    SptReleaseUnavailableError,
)
from sptmod.core.game_dir import is_game_dir
from sptmod.core.installation.unfinished import Unfinished
from sptmod.core.repo import ensure_git_available

# Every creation waits several times until the disk has written everything.
pytestmark = pytest.mark.timeout(60)

UNFINISHED = "sptmod-unfinished"


class Usage(NamedTuple):
    """What the system says about a disk."""

    total: int
    used: int
    free: int


@pytest.fixture
def live(tmp_path: Path) -> Path:
    """The player's own game."""
    return make_game(tmp_path / "live")


@pytest.fixture
def target(tmp_path: Path) -> Path:
    """The folder for the new installation; it does not exist yet."""
    return tmp_path / "games/SPT5"


@pytest.fixture
def source(spt_release_source: SptReleaseSource, make_archive: MakeArchive) -> SptReleaseSource:
    """A release source that offers the release for the game."""
    offer_release(spt_release_source, make_archive)
    return spt_release_source


def _begin(game: Path, folder: Path, until: str) -> None:
    """Create an installation and end the call at the first report of the step ``until``."""

    def stop(step: str, percent: int, message: str) -> None:
        del percent, message
        if step == until:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        services.create_new_installation(game, folder, SPT, stop)


@pytest.mark.usefixtures("source")
def test_the_installation_is_complete_and_set_up_and_the_game_is_untouched(live: Path, target: Path) -> None:
    """The whole release lies over the copy, its programs can run, and nothing of ours is left.

    Setup: one file of the game is read-only, as a launcher may leave it, so a
    change of its mode would show.
    """
    (live / "UnityPlayer.dll").chmod(0o444)
    before = fingerprint(live)
    steps: list[str] = []

    def note(step: str, percent: int, message: str) -> None:
        assert 0 <= percent <= 100
        assert message
        steps.append(step)

    result = services.create_new_installation(live, target, SPT, note)

    assert (result.game_dir, result.spt_version, result.client_build) == (target, SPT, BUILD)
    assert contents(target) == finished_installation(live)
    assert not (target / UNFINISHED).exists()
    assert services.status(target) == services.StatusReport(spt_version=SPT)
    listed = subprocess.run(["git", "ls-files"], cwd=target, capture_output=True, text=True, check=True)
    managed = set(listed.stdout.splitlines())
    assert {"version.dll", "dotnet/coreclr.dll", "BepInEx/unity-libs/6000.5.7.zip"} <= managed
    # Updates never write settings, so only a new installation brings them.
    settings = {name: text for name, text in release_files().items() if name.startswith("BepInEx/config/")}
    assert len(settings) > 1
    assert {name: (target / name).read_text(encoding="utf-8") for name in settings} == settings
    assert settings.keys() <= managed
    assert all(os.access(target / SERVER / name, os.X_OK) for name in ("SPT.Server.Linux", "SPT.Launcher.Linux"))
    assert list(dict.fromkeys(steps)) == ["check", "copy", "download", "extract", "setup"]
    assert fingerprint(live) == before


@pytest.mark.usefixtures("source")
def test_the_plan_names_the_steps_and_changes_nothing(live: Path, target: Path) -> None:
    """The newest release is planned with every step, and the folder is not even created."""
    plan = services.plan_new_installation(live, target)

    assert (plan.verdict, plan.ready, plan.problem, plan.continues) == ("fits", True, "", False)
    assert (plan.spt_version, plan.client_build, plan.target) == (SPT, BUILD, target)
    assert [step.name for step in plan.steps] == ["check", "copy", "download", "extract", "setup"]
    assert plan.copy_size == plan.source.size
    assert plan.needed_space >= 5 * plan.download_size
    assert not target.exists()


@pytest.mark.usefixtures("source")
def test_without_a_folder_only_the_game_is_judged(live: Path) -> None:
    """The player learns whether the game fits before choosing a folder."""
    plan = services.plan_new_installation(live)

    assert plan.verdict == "fits"
    assert not plan.ready
    assert "folder" in plan.problem


@pytest.mark.parametrize(
    ("build", "verdict", "words"),
    [
        pytest.param(OLDER_BUILD, "too_old", "Update the game first with its launcher or Steam", id="too-old"),
        pytest.param(NEWER_BUILD, "newer", "download servers cannot be reached", id="newer"),
    ],
)
@pytest.mark.usefixtures("source")
def test_a_game_of_another_build_is_refused_with_what_to_do(
    tmp_path: Path, target: Path, build: int, verdict: str, words: str
) -> None:
    """The plan says it with and without a folder, and creating changes nothing.

    Setup: nobody can be asked how to turn a newer game back.
    """
    game = make_game(tmp_path / "other", build)

    for plan in (services.plan_new_installation(game), services.plan_new_installation(game, target)):
        assert (plan.verdict, plan.ready) == (verdict, False)
        assert words in plan.problem
    with pytest.raises((ClientBuildMismatchError, SptReleaseUnavailableError), match=words):
        services.create_new_installation(game, target, SPT)
    assert not target.parent.exists()


@pytest.mark.parametrize("place", ["live/new", "live", "."], ids=["inside-the-game", "the-game", "around-the-game"])
@pytest.mark.usefixtures("source")
def test_game_and_installation_never_lie_in_one_another(tmp_path: Path, live: Path, place: str) -> None:
    """Building there would change the player's own game."""
    before = fingerprint(live)

    with pytest.raises(InstallationTargetError, match="in one another"):
        services.create_new_installation(live, tmp_path / place, SPT)

    assert fingerprint(live) == before


@pytest.mark.usefixtures("source")
def test_a_folder_that_leads_into_the_game_under_another_name_is_refused(
    tmp_path: Path, live: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Paths that differ do not prove that the folders do, and nothing is created before that is known.

    Setup: a link the system does not resolve stands for a mounted folder,
    which only an administrator could make.
    """
    (tmp_path / "alias").symlink_to(live)
    before = fingerprint(live)
    monkeypatch.setattr(os.path, "realpath", unresolved)

    for use in (services.plan_new_installation, services.create_new_installation):
        with pytest.raises(InstallationTargetError, match="in one another"):
            use(live, tmp_path / "alias/new", SPT)

    assert fingerprint(live) == before


@pytest.mark.usefixtures("source")
def test_a_game_that_lacks_what_it_needs_is_refused(live: Path, target: Path) -> None:
    """Neither the plan nor the creation begins with a game that cannot start."""
    (live / "GameAssembly.dll").write_bytes(b"cut off")

    for use in (services.plan_new_installation, services.create_new_installation):
        with pytest.raises(LiveClientError, match=r"GameAssembly\.dll.*check the game files"):
            use(live, target, SPT)

    assert not target.exists()


@pytest.mark.usefixtures("source")
def test_other_missing_files_are_a_warning_the_player_can_accept(live: Path, target: Path) -> None:
    """The number and up to three names are enough to decide, and files nobody lists are never mentioned.

    Setup: four listed files that the game can start without; one of them is
    there with another size. The copy is made from what is there.
    """
    names = [f"EscapeFromTarkov_Data/part{number}.bin" for number in range(4)]
    listed = json.loads((live / "ConsistencyInfo").read_text(encoding="utf-8"))
    listed["Entries"] += [{"Path": name, "Size": 9} for name in names]
    (live / "ConsistencyInfo").write_text(json.dumps(listed), encoding="utf-8")
    (live / names[0]).write_bytes(b"short")
    (live / "EscapeFromTarkov_Data/own.cfg").write_bytes(b"not listed")

    plan = services.plan_new_installation(live, target, SPT)
    result = services.create_new_installation(live, target, SPT)

    assert plan.ready
    [warning] = plan.warnings
    assert all(words in warning for words in ("4 files", *names[:3], "check the game files"))
    assert names[3] not in warning
    assert "own.cfg" not in warning
    assert plan.warnings[0] in result.warnings
    assert contents(target) == finished_installation(live)


@pytest.mark.usefixtures("source")
def test_one_missing_file_is_named_and_a_complete_game_gives_no_warning(live: Path, target: Path) -> None:
    """The copy finished before it is not judged again: what the game looks like later says nothing about it."""
    assert not services.plan_new_installation(live, target, SPT).warnings
    _begin(live, target, "download")
    (live / "EscapeFromTarkov_Data/globalgamemanagers").unlink()

    [warning] = services.plan_new_installation(live, target.with_name("other"), SPT).warnings

    assert "1 file of" in warning
    assert not services.plan_new_installation(live, target, SPT).warnings


@pytest.mark.usefixtures("source")
def test_a_game_without_a_list_of_its_files_is_taken_with_a_warning(live: Path, target: Path) -> None:
    """Nothing is known to be missing, and that is said."""
    (live / "ConsistencyInfo").unlink()

    plan = services.plan_new_installation(live, target, SPT)

    assert plan.ready
    assert "could not be checked" in plan.warnings[0]


@pytest.mark.parametrize("place", ["client", "client/EscapeFromTarkov_Data", "release"])
@pytest.mark.usefixtures("source")
def test_a_link_from_the_unfinished_folder_into_the_game_is_not_followed(
    tmp_path: Path, live: Path, target: Path, place: str
) -> None:
    """Going on would delete or replace files of the player's own game.

    Setup: the creation stopped after copying, and a part of what it built was
    replaced by a link to the live game.
    """
    _begin(live, target, "download")
    link = target / UNFINISHED / place
    if link.exists():
        link.rename(tmp_path / "moved")
    link.symlink_to(live / "EscapeFromTarkov_Data" if "/" in place else live)
    before = fingerprint(live)

    with pytest.raises(InstallationTargetError, match=f"{place} is a link"):
        services.create_new_installation(live, target, SPT)

    assert fingerprint(live) == before


@pytest.mark.usefixtures("source")
def test_a_folder_without_the_game_is_refused(tmp_path: Path, target: Path) -> None:
    """The error of reading the game reaches the caller."""
    with pytest.raises(LiveClientError):
        services.plan_new_installation(tmp_path, target)


@pytest.mark.usefixtures("source")
def test_a_running_game_stops_it_before_anything_is_written(
    live: Path, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A game that runs may be writing the very files that are copied."""
    monkeypatch.setattr(game_dir, "running_game_processes", lambda: ["EscapeFromTarkov.exe"])

    with pytest.raises(GameRunningError):
        services.create_new_installation(live, target, SPT)

    assert not target.exists()


@pytest.mark.parametrize("is_same_disk", [True, False], ids=["one-disk", "downloads-elsewhere"])
@pytest.mark.parametrize("is_shared", [True, False], ids=["shared", "full-copy"])
def test_the_needed_space_counts_what_really_takes_some(
    live: Path,
    target: Path,
    source: SptReleaseSource,
    monkeypatch: pytest.MonkeyPatch,
    is_shared: bool,
    is_same_disk: bool,
) -> None:
    """Shared data costs nothing and a download on another disk is not counted.

    Setup: the system is asked about sharing and about both disks; one byte
    less than needed is free where the installation goes.
    """
    [release] = services.list_installable_releases()
    download = release.download_size or 0

    def share(*request: object) -> int:
        del request
        if not is_shared:
            raise OSError(errno.EOPNOTSUPP, os.strerror(errno.EOPNOTSUPP))
        return 0

    copy = 0 if is_shared else services.plan_new_installation(live, spt_version=SPT).copy_size
    needed = copy + 4 * download + (download if is_same_disk else 0)
    free = needed - 1

    def usage(path: Path) -> Usage:
        is_target = Path(path) in target.parents
        return Usage(1000 if is_target or is_same_disk else 2000, 0, free)

    monkeypatch.setattr(fcntl, "ioctl", share)
    monkeypatch.setattr(shutil, "disk_usage", usage)

    plan = services.plan_new_installation(live, target, SPT)

    assert (plan.shares_data, plan.needed_space, plan.free_space) == (is_shared, needed, free)
    assert not plan.ready
    assert "not enough space" in plan.problem
    with pytest.raises(InstallationTargetError, match="not enough space"):
        services.create_new_installation(live, target, SPT)
    free = needed
    assert services.plan_new_installation(live, target, SPT).ready
    assert source.list_calls == 1


def test_what_is_copied_already_needs_no_space_again(
    live: Path, target: Path, source: SptReleaseSource, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copy that stopped halfway because the disk is nearly full can go on.

    Setup: the player stops after the first files; the disk shares no data.
    """
    del source

    def refuse(*request: object) -> int:
        del request
        raise OSError(errno.EOPNOTSUPP, os.strerror(errno.EOPNOTSUPP))

    monkeypatch.setattr(fcntl, "ioctl", refuse)
    whole = services.plan_new_installation(live, target)

    def stop(step: str, percent: int, message: str) -> None:
        del message
        if step == "copy" and percent > 50:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        services.create_new_installation(live, target, SPT, stop)

    rest = services.plan_new_installation(live, target)
    assert rest.continues
    assert 0 < rest.copy_size < whole.copy_size
    assert whole.needed_space - rest.needed_space == whole.copy_size - rest.copy_size


@pytest.mark.parametrize(
    ("until", "left"),
    [
        pytest.param("copy", ["check", "copy", "download", "extract", "setup"], id="copying"),
        pytest.param("download", ["check", "download", "extract", "setup"], id="downloading"),
        pytest.param("extract", ["check", "download", "extract", "setup"], id="unpacking"),
        pytest.param("setup", ["check", "setup"], id="setting-up"),
    ],
)
@pytest.mark.usefixtures("source")
def test_continuing_does_only_what_is_left(live: Path, target: Path, until: str, left: list[str]) -> None:
    """The plan lists the remaining steps, and the next call completes them."""
    _begin(live, target, until)
    assert not is_game_dir(target)

    plan = services.plan_new_installation(live, target, SPT)

    assert plan.continues
    assert plan.ready
    assert [step.name for step in plan.steps] == left
    services.create_new_installation(live, target, SPT)
    assert contents(target) == finished_installation(live)


def test_a_copied_game_needs_neither_the_old_build_nor_the_source_again(
    live: Path, target: Path, source: SptReleaseSource, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Steam updates the game while the installation waits; the copy is the right one already.

    Setup: everything is built, then the game becomes a newer one and the
    release source answers no more, with nothing stored about it.
    """
    expected = finished_installation(live)
    _begin(live, target, "setup")
    shutil.rmtree(live)
    make_game(live, NEWER_BUILD)
    source.unavailable()
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))

    services.create_new_installation(live, target, SPT)

    assert contents(target) == expected


def test_another_game_or_version_does_not_continue_what_is_there(
    tmp_path: Path, live: Path, target: Path, source: SptReleaseSource, make_archive: MakeArchive
) -> None:
    """Mixing two installations is refused with what the folder holds."""
    offer_release(source, make_archive, "4.1.9")
    other = make_game(tmp_path / "second")
    _begin(live, target, "download")

    for game, version in ((other, SPT), (live, "4.1.9")):
        plan = services.plan_new_installation(game, target, version)
        assert (plan.ready, plan.continues) == (False, False)
        with pytest.raises(InstallationTargetError, match=f"unfinished installation of SPT {SPT}.*{live}"):
            services.create_new_installation(game, target, version)


@pytest.mark.usefixtures("source")
def test_a_cancelled_creation_goes_on_later(live: Path, target: Path) -> None:
    """Cancelling at any report ends the call soon, and the last call completes the installation.

    Setup: every call is cancelled one report later than the one before, until
    one comes through. Once the finished parts move to their place, a
    cancellation comes too late.
    """
    stops = 0
    for allowed in range(1, 100):
        seen = 0

        def cancel(step: str, percent: int, message: str, last: int = allowed) -> None:
            nonlocal seen
            del percent, message
            seen += 1
            if seen == last + 1 and step not in ("check", "setup"):
                assert str(target) in services.cancel_new_installation(target).message

        try:
            services.create_new_installation(live, target, SPT, cancel)
        except InstallationCancelledError as error:
            assert "continue" in str(error)
            assert not is_game_dir(target)
            stops += 1
            continue
        break

    assert stops
    assert contents(target) == finished_installation(live)


@pytest.mark.parametrize("until", ["", "download"], ids=["new", "continued"])
@pytest.mark.usefixtures("source")
def test_a_creation_can_be_cancelled_while_it_still_plans(
    live: Path, target: Path, until: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Looking at the game and the disk takes a while, and a request made then counts.

    Setup: the player cancels at the moment the system is asked about the disk.
    A creation that had not begun leaves nothing behind.
    """
    if until:
        _begin(live, target, until)
    really = shutil.disk_usage
    steps: list[str] = []

    def cancel(path: Path) -> object:
        services.cancel_new_installation(target)
        return really(path)

    def note(step: str, percent: int, message: str) -> None:
        del percent, message
        steps.append(step)

    with monkeypatch.context() as patch, pytest.raises(InstallationCancelledError):
        patch.setattr(shutil, "disk_usage", cancel)
        services.create_new_installation(live, target, SPT, note)

    assert set(steps) <= {"check"}
    assert target.exists() == bool(until)
    services.create_new_installation(live, target, SPT)
    assert contents(target) == finished_installation(live)


@pytest.mark.usefixtures("source")
def test_a_creation_can_be_cancelled_while_the_release_is_added(
    live: Path, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request made while files of the release move stops before the next one."""
    really = os.replace
    moved: list[str] = []

    def cancel(old: str | Path, new: str | Path) -> None:
        if "/release/" in str(old):
            moved.append(str(new))
            services.cancel_new_installation(target)
        really(old, new)

    with monkeypatch.context() as patch, pytest.raises(InstallationCancelledError):
        patch.setattr(os, "replace", cancel)
        services.create_new_installation(live, target, SPT)

    assert len(moved) == 1


@pytest.mark.usefixtures("source")
def test_a_second_call_leaves_the_request_to_cancel_the_first_alone(live: Path, target: Path) -> None:
    """Starting again in the same folder must not keep a stopped creation running."""

    def cancel_and_start_again(step: str, percent: int, message: str) -> None:
        del percent, message
        if step == "copy":
            services.cancel_new_installation(target)
            with pytest.raises(OperationInProgressError):
                services.create_new_installation(live, target, SPT)

    with pytest.raises(InstallationCancelledError):
        services.create_new_installation(live, target, SPT, cancel_and_start_again)


@pytest.fixture
def without_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A computer without git; the remembered answer is asked for again before and after."""
    with monkeypatch.context() as patch:
        (tmp_path / "no-programs").mkdir()
        patch.setenv("PATH", str(tmp_path / "no-programs"))
        with suppress(GitMissingError):
            ensure_git_available(recheck=True)
        yield
    ensure_git_available(recheck=True)


@pytest.mark.usefixtures("source", "without_git")
def test_a_missing_program_is_named_before_anything_is_copied(tmp_path: Path, live: Path, target: Path) -> None:
    """The plan and the creation say what to install; a game that does not fit is said first."""
    plan = services.plan_new_installation(live, target)

    assert not plan.ready
    assert "https://git-scm.com/downloads" in plan.problem
    with pytest.raises(GitMissingError):
        services.create_new_installation(live, target, SPT)
    assert not target.exists()
    other = services.plan_new_installation(make_game(tmp_path / "other", OLDER_BUILD), target)
    assert other.problem == other.message


@pytest.mark.usefixtures("source")
def test_a_game_updated_during_the_copy_leaves_nothing_of_the_old_one(live: Path, target: Path) -> None:
    """The rest of an interrupted copy is made from the game as it is now, and so is the note about it.

    Setup: the call ends after most files; then an update replaces a folder by
    a file of the same name. The build noted before is another one.
    """

    def stop(step: str, percent: int, message: str) -> None:
        del message
        if step == "copy" and percent > 90:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        services.create_new_installation(live, target, SPT, stop)
    unfinished = Unfinished(target)
    old = "EscapeFromTarkov_Data/StreamingAssets/Windows"
    assert (unfinished.client / old / "maps/factory.bundle").is_file()
    begun = unfinished.read()
    assert begun is not None
    unfinished.write(replace(begun, source_build=OLDER_BUILD))
    shutil.rmtree(live / old)
    (live / old).write_bytes(b"one file now")

    _begin(live, target, "download")

    state = unfinished.read()
    assert state is not None
    assert state.source_build == BUILD
    services.create_new_installation(live, target, SPT)
    assert contents(target) == finished_installation(live)


def test_cancelling_wins_over_a_download_that_fails_meanwhile(
    live: Path, target: Path, spt_release_source: SptReleaseSource, make_archive: MakeArchive
) -> None:
    """The player asked to stop, so the lost connection that ends the waiting is no news.

    Setup: the player cancels while the server sends nothing, then the
    connection times out.
    """
    route = offer_release(spt_release_source, make_archive)

    def stall(request: httpx.Request) -> httpx.Response:
        services.cancel_new_installation(target)
        raise httpx.ReadTimeout("nothing arrived", request=request)

    route.mock(side_effect=stall)

    with pytest.raises(InstallationCancelledError):
        services.create_new_installation(live, target, SPT)


@pytest.mark.parametrize(
    "use",
    [
        pytest.param(services.init_game_dir, id="init"),
        pytest.param(services.status, id="status"),
        pytest.param(services.list_mods, id="list-mods"),
        pytest.param(services.history, id="history"),
        pytest.param(services.snapshot, id="snapshot"),
        pytest.param(partial(services.set_spt_version, version=SPT), id="set-version"),
        pytest.param(partial(services.launch_profile, profile_id="abc"), id="launch"),
        pytest.param(services.stop_game, id="stop"),
        pytest.param(partial(services.remove_mod, name="SAIN"), id="change-of-a-mod"),
    ],
)
@pytest.mark.usefixtures("source")
def test_an_unfinished_installation_is_no_installation_for_anybody_else(
    live: Path, target: Path, monkeypatch: pytest.MonkeyPatch, use: Callable[[Path], object]
) -> None:
    """Every other use is refused with how to go on, and creating again completes the installation.

    Setup: everything is in its place, and then the setup is refused because
    the server was started.
    """
    _stop_before_setup(live, target, monkeypatch)
    before = fingerprint(target)

    with pytest.raises(NotAGameDirError, match="not finished.*New installation.*sptmod new create"):
        use(target)

    assert fingerprint(target) == before
    services.create_new_installation(live, target, SPT)
    assert contents(target) == finished_installation(live)


def _stop_before_setup(live_game: Path, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Create an installation that ends when everything is in its place but not set up."""
    calls: list[str] = []

    def runs_later() -> list[str]:
        calls.append("asked")
        return ["SPT.Server"] if len(calls) > 1 else []

    with monkeypatch.context() as patch, pytest.raises(GameRunningError):
        patch.setattr(game_dir, "running_game_processes", runs_later)
        services.create_new_installation(live_game, folder, SPT)
    assert is_game_dir(folder)


def test_there_is_nothing_to_cancel_in_another_folder(target: Path) -> None:
    """Asking creates no folder."""
    with pytest.raises(InstallationTargetError):
        services.cancel_new_installation(target)

    assert not target.exists()


@pytest.mark.parametrize("until", ["copy", "extract"], ids=["copying", "unpacking"])
@pytest.mark.usefixtures("source")
def test_a_full_disk_is_explained(
    live: Path, target: Path, until: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the system refuses ends in plain words, and the next call goes on."""
    really = os.replace

    def refuse(old: str | Path, new: str | Path) -> None:
        is_release = "/release/" in str(old)
        if str(target) in str(new) and "/client/" in str(new) and is_release == (until == "extract"):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        really(old, new)

    with monkeypatch.context() as patch, pytest.raises(InstallationFailedError, match="disk is full"):
        patch.setattr(os, "replace", refuse)
        services.create_new_installation(live, target, SPT)

    services.create_new_installation(live, target, SPT)
    assert contents(target) == finished_installation(live)


def test_a_full_disk_while_unpacking_is_explained_and_keeps_the_download(
    live: Path, target: Path, source: SptReleaseSource, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The archive is fine, so it is neither called unreadable nor fetched again."""

    def refuse(*_: object) -> None:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    with monkeypatch.context() as patch, pytest.raises(InstallationFailedError, match="disk is full"):
        patch.setattr(zipfile.ZipFile, "extractall", refuse)
        services.create_new_installation(live, target, SPT)

    source.unavailable()
    services.create_new_installation(live, target, SPT)
    assert contents(target) == finished_installation(live)


@pytest.mark.usefixtures("source")
def test_a_foreign_history_in_the_folder_is_never_taken_over(
    live: Path, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Somebody else's records stay, the player is told, and the installation stays unfinished.

    Setup: the setup is refused once after everything has moved to its place,
    then somebody creates a folder ``.git`` there. With it gone the next call
    completes the installation.
    """
    _stop_before_setup(live, target, monkeypatch)
    (target / ".git").mkdir()
    (target / ".git/HEAD").write_text("ref: refs/heads/theirs\n", encoding="utf-8")
    (target / ".git/notes").write_text("theirs", encoding="utf-8")

    with pytest.raises(ConflictError):
        services.create_new_installation(live, target, SPT)

    assert (target / ".git/notes").read_text(encoding="utf-8") == "theirs"
    assert (target / UNFINISHED).is_dir()
    shutil.move(target / ".git", target.parent / "moved-away")
    services.create_new_installation(live, target, SPT)
    assert contents(target) == finished_installation(live)
    assert not (target / UNFINISHED).exists()


@pytest.mark.timeout(600)
@pytest.mark.parametrize("fault", [Fault.KILLED, Fault.REFUSED, Fault.DISK_FULL])
@pytest.mark.usefixtures("source")
def test_a_creation_disturbed_at_any_step_can_be_continued(
    tmp_path: Path, fault: Fault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wherever it ends, the folder looks complete only when it is, and the next call completes it.

    Setup: the whole creation, killed or hindered at each change of a file and
    each call of git, its download included. Once the last note about the
    installation is gone, the installation has to be complete and set up
    already; then at most our own empty folder is left.
    """
    template = tmp_path / "template"
    make_game(template / "live")
    before = fingerprint(template / "live")
    expected = finished_installation(template / "live")

    def create(root: Path) -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(root / "cache"))
        services.create_new_installation(root / "live", root / "new", SPT)

    def judge(root: Path, ended: int) -> list[str]:
        new = root / "new"
        found: list[str] = []
        if (is_game_dir(new) or ended == 0) and contents(new) != expected:
            found.append("the folder looked finished too early")
        if not is_game_dir(new) or any((new / UNFINISHED).glob("*")):
            try:
                create(root)
            except (SptmodError, OSError) as error:
                return [*found, f"it cannot be continued: {error}"]
            if (new / UNFINISHED).exists():
                found.append("our folder is left")
        if contents(new) != expected or services.status(new).spt_version != SPT:
            found.append("the installation is not complete")
        if fingerprint(root / "live") != before:
            found.append("the live game was changed")
        return found

    (tmp_path / "scratch").mkdir()
    scenario = Scenario(template=template, operation=create, follow_up=create, scratch=tmp_path / "scratch")

    assert not problems_after_every_step(scenario, fault, judge)
