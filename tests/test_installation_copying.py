"""Copying the player's own game into a new installation.

The copy takes long and the original is the only game the player has. So the
original is only ever read, a copy that was cut off goes on where it stopped,
and no file that is incomplete or from another state of the game ever stands
under its real name. Whether the file system can share data is decided by the
tests, not by the disk the suite happens to run on.
"""

import errno
import fcntl
import os
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from new_installations import unresolved
from sptmod.core.errors import (
    InstallationCancelledError,
    InstallationFailedError,
    InstallationTargetError,
    LiveClientError,
)
from sptmod.core.installation.copying import copy_client, plan_copy, refuse_overlap, shares_data

MEBIBYTE = 1024 * 1024
LONG_AGO = 1_600_000_000

FILES = {
    "EscapeFromTarkov.exe": b"the game",
    "BattlEye/BEClient.dll": b"guard",
    "EscapeFromTarkov_Data/Logs/kept.txt": b"not the folder of the game's logs",
    "EscapeFromTarkov_Data/empty.bin": b"",
}


def _nothing() -> None:
    """Stand for a player who does not cancel."""


def _refuse_sharing(target: int, request: int, source: int) -> int:
    """Take the place of ``fcntl.ioctl`` on a file system that cannot share data."""
    del target, request, source
    raise OSError(errno.EOPNOTSUPP, os.strerror(errno.EOPNOTSUPP))


def _share(target: int, request: int, source: int) -> int:
    """Take the place of ``fcntl.ioctl`` on a file system that can share data."""
    del request
    size = os.fstat(source).st_size
    if size > MEBIBYTE:
        os.truncate(target, size)
    else:
        os.pwrite(target, os.pread(source, size, 0), 0)
    return 0


@pytest.fixture
def no_sharing(monkeypatch: pytest.MonkeyPatch) -> None:
    """A file system that has to copy every byte."""
    monkeypatch.setattr(fcntl, "ioctl", _refuse_sharing)


@pytest.fixture
def sharing(monkeypatch: pytest.MonkeyPatch) -> None:
    """A file system that lets two files share their data."""
    monkeypatch.setattr(fcntl, "ioctl", _share)


@pytest.fixture
def live(tmp_path: Path) -> Path:
    """The player's own game: a few files, last changed long ago."""
    root = tmp_path / "live"
    for name, content in FILES.items():
        _write(root / name, content)
    return root


def _write(path: Path, content: bytes) -> None:
    """Write a file of the game that was last changed long ago."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, (LONG_AGO, LONG_AGO))


def _sparse(path: Path, size: int) -> None:
    """Create a file of ``size`` bytes that takes no space on the disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    os.truncate(path, size)


def _contents(root: Path) -> dict[str, bytes]:
    """Return every file below ``root``."""
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def _at_call(number: int, action: Callable[[], object]) -> Callable[[], None]:
    """Return a check that runs ``action`` when it is called for the ``number``-th time."""
    calls = 0

    def check() -> None:
        nonlocal calls
        calls += 1
        if calls == number:
            action()

    return check


def _cancel() -> None:
    """Stand for a player who cancels."""
    raise InstallationCancelledError("stopped")


def test_the_plan_leaves_out_logs_backups_and_what_a_patch_replaces(live: Path) -> None:
    """Logs, backups and skipped files are not planned, whatever their casing.

    Setup: such files next to ordinary ones. Only a ``Logs`` folder at the top
    is the game's log folder, and a link in a place that is left out is no
    reason to refuse, because nobody follows it.
    """
    _write(live / "logs/today/trace.log", b"noise")
    _write(live / "Data/old.dll.BAK", b"old")
    _write(live / "Data/Patched.dll", b"replaced")
    (live / "Data/link.bak").symlink_to(live / "EscapeFromTarkov.exe")

    plan = plan_copy(live, ["data/PATCHED.dll"])

    assert plan.source == live
    assert {file.as_posix() for file in plan.files} == set(FILES)
    assert plan.size == sum(map(len, FILES.values()))


@pytest.mark.parametrize("target", ["EscapeFromTarkov.exe", "BattlEye", "nowhere"], ids=["file", "folder", "dangling"])
def test_a_link_inside_the_game_is_refused_by_name(live: Path, target: str) -> None:
    """A link could lead anywhere, so the plan names it instead of following it."""
    (live / "BattlEye/elsewhere").symlink_to(live / target)

    with pytest.raises(LiveClientError, match="elsewhere"):
        plan_copy(live)


def test_something_that_is_no_file_is_refused_by_name(live: Path) -> None:
    """A pipe inside the game would block the copy forever, so it is refused."""
    os.mkfifo(live / "pipe")

    with pytest.raises(LiveClientError, match="pipe"):
        plan_copy(live)


def test_a_game_that_cannot_be_read_is_refused(tmp_path: Path) -> None:
    """A folder that is not there gives a plain sentence with its name."""
    with pytest.raises(LiveClientError, match="missing"):
        plan_copy(tmp_path / "missing")


@pytest.mark.parametrize("target", ["", "SPT", "games/new/SPT"], ids=["existing", "new", "new-in-new-folders"])
def test_sharing_is_found_out_without_leaving_anything(live: Path, tmp_path: Path, sharing: None, target: str) -> None:
    """The nearest existing folder answers for a target that is not there yet.

    Afterwards neither side has a new file or folder, and the game is as it was.
    """
    del sharing
    place = tmp_path / "disk"
    place.mkdir()

    assert shares_data(live, place / target)

    assert not list(place.iterdir())
    assert _contents(live) == FILES


def test_a_refusal_of_the_file_system_means_no_sharing(live: Path, tmp_path: Path, no_sharing: None) -> None:
    """A file system that cannot share data says so with an error."""
    del no_sharing

    assert not shares_data(live, tmp_path / "new")


def test_without_a_small_file_there_is_nothing_to_try_with(tmp_path: Path, sharing: None) -> None:
    """Empty files prove nothing and big ones are not touched for a trial, so the answer is no."""
    del sharing
    _sparse(tmp_path / "live/empty", 0)
    _sparse(tmp_path / "live/big", 8 * MEBIBYTE)

    assert not shares_data(tmp_path / "live", tmp_path / "new")


@pytest.mark.parametrize("place", ["", "new/SPT"], ids=["the-game-itself", "below-the-game"])
def test_nothing_is_ever_written_into_the_live_game(live: Path, place: str) -> None:
    """A target inside the live game is refused before anything is tried or copied there."""
    plan = plan_copy(live)

    with pytest.raises(InstallationTargetError, match="live"):
        shares_data(live, live / place)
    with pytest.raises(InstallationTargetError, match="live"):
        copy_client(plan, live / place, None, _nothing)

    assert _contents(live) == FILES


@pytest.mark.parametrize("way", ["into-the-game", "around-the-game"])
def test_the_same_folder_under_another_name_is_recognised(
    live: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    """A mounted folder or another casing leads into the game under a name that does not show it.

    Setup: mounting takes an administrator, so a link stands for it. The system
    is kept from resolving links, which makes it look like a mount: another
    path, nothing to resolve, the same folder.
    """
    alias = tmp_path / "alias"
    alias.symlink_to(live if way == "into-the-game" else live.parent)
    monkeypatch.setattr(os.path, "realpath", unresolved)
    source, target = (live, alias / "new") if way == "into-the-game" else (alias / "live", tmp_path)

    with pytest.raises(InstallationTargetError, match="in one another"):
        refuse_overlap(source, target)


@pytest.mark.parametrize("disk", ["sharing", "no_sharing"])
def test_the_copy_is_complete_and_independent(
    live: Path, tmp_path: Path, request: pytest.FixtureRequest, disk: str
) -> None:
    """Every planned file arrives with its content and time, and belongs to the player.

    Setup: a file of the game is read-only. The copy can be changed, and doing
    that does not reach the original, as it would through a hard link.
    """
    request.getfixturevalue(disk)
    (live / "EscapeFromTarkov.exe").chmod(0o444)
    target = tmp_path / "new/client"

    copy_client(plan_copy(live), target, None, _nothing)

    assert _contents(target) == FILES
    assert all((target / name).stat().st_mtime == LONG_AGO for name in FILES)
    (target / "EscapeFromTarkov.exe").write_bytes(b"patched")
    assert _contents(live) == FILES


def test_a_repeated_call_copies_only_what_is_missing_or_different(live: Path, tmp_path: Path) -> None:
    """Files that arrived stay untouched; missing, cut off and outdated ones are copied.

    Setup: after a complete copy one file is gone, one is shorter, one carries
    another time, and a killed attempt left a half-written draft.
    """
    _write(live / "same-size.dll", b"new")
    target = tmp_path / "client"
    plan = plan_copy(live)
    copy_client(plan, target, None, _nothing)
    kept = (target / "EscapeFromTarkov.exe").stat()
    (target / "EscapeFromTarkov_Data/empty.bin").unlink()
    (target / "EscapeFromTarkov_Data/empty.bin.part").write_bytes(b"half of something")
    _write(target / "BattlEye/BEClient.dll", b"gu")
    (target / "same-size.dll").write_bytes(b"old")

    copy_client(plan, target, None, _nothing)

    assert _contents(target) == _contents(live)
    again = (target / "EscapeFromTarkov.exe").stat()
    assert (again.st_ino, again.st_ctime_ns) == (kept.st_ino, kept.st_ctime_ns)


def test_a_file_named_like_a_draft_is_copied_as_well(live: Path, tmp_path: Path) -> None:
    """A file of the game that ends in ``.part`` is no draft of its neighbour."""
    _write(live / "EscapeFromTarkov.exe.part", b"part of the game")

    copy_client(plan_copy(live), tmp_path / "client", None, _nothing)

    assert _contents(tmp_path / "client") == _contents(live)


def test_a_file_gets_its_name_only_after_it_is_on_the_disk(
    live: Path, tmp_path: Path, no_sharing: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A power cut must not leave a file that looks complete and holds nothing.

    Size and time decide later whether a file is done, so its content has to be
    on the disk before it stands under its name.
    """
    del no_sharing
    target = tmp_path / "client"
    flushed: list[str] = []

    def note(descriptor: int) -> None:
        draft = Path(os.readlink(f"/proc/self/fd/{descriptor}"))
        assert not draft.with_suffix("").exists()
        flushed.append(draft.relative_to(target).as_posix())

    monkeypatch.setattr(os, "fsync", note)

    copy_client(plan_copy(live), target, None, _nothing)

    assert sorted(flushed) == sorted(f"{name}.part" for name in FILES)


def test_progress_counts_bytes_and_stays_quiet_in_between(tmp_path: Path, sharing: None) -> None:
    """One report per percent, in GB, and none for the many files that change nothing.

    Setup: two big files with a hundred tiny ones between them. Everything
    counts again when the copy is repeated, because it is there.
    """
    del sharing
    game = tmp_path / "live"
    _sparse(game / "a.bin", 1_500_000_000)
    for number in range(100):
        _write(game / f"b{number}.txt", b"tiny")
    _sparse(game / "c.bin", 499_999_600)
    reports: list[tuple[str, int, str]] = []

    def progress(step: str, percent: int, message: str) -> None:
        reports.append((step, percent, message))

    plan = plan_copy(game)
    copy_client(plan, tmp_path / "client", progress, _nothing)

    expected = [
        ("copy", 0, "Copying the game: 0.0 of 2.0 GB"),
        ("copy", 75, "Copying the game: 1.5 of 2.0 GB"),
        ("copy", 100, "Copying the game: 2.0 of 2.0 GB"),
    ]
    assert reports == expected
    reports.clear()
    copy_client(plan, tmp_path / "client", progress, _nothing)
    assert reports == expected


def test_a_slow_copy_reports_every_second(tmp_path: Path, sharing: None) -> None:
    """A copy that stays within one percent for a second still shows that it lives."""
    del sharing
    _write(tmp_path / "live/a.txt", b"tiny")
    _sparse(tmp_path / "live/b.bin", 500_000_000)
    percents: list[int] = []

    copy_client(
        plan_copy(tmp_path / "live"),
        tmp_path / "client",
        lambda step, percent, message: percents.append(percent),
        lambda: time.sleep(1.01) if not percents[1:] else None,
    )

    assert percents == [0, 0, 100]


def test_an_empty_plan_is_complete_at_once(tmp_path: Path) -> None:
    """Nothing to copy is no error and ends at one hundred percent."""
    (tmp_path / "live").mkdir()
    percents: list[int] = []

    copy_client(
        plan_copy(tmp_path / "live"),
        tmp_path / "client",
        lambda step, percent, message: percents.append(percent),
        _nothing,
    )

    assert percents == [100]


def test_cancelling_stops_in_the_middle_of_a_big_file(tmp_path: Path, no_sharing: None) -> None:
    """The player does not wait for the end of a file, and no half file stays.

    Setup: one file above 16 MiB, cancelled at the second look. The next call
    completes it.
    """
    del no_sharing
    _sparse(tmp_path / "live/big.bin", 17 * MEBIBYTE)
    plan = plan_copy(tmp_path / "live")
    target = tmp_path / "client"

    with pytest.raises(InstallationCancelledError):
        copy_client(plan, target, None, _at_call(2, _cancel))

    assert not _contents(target)
    copy_client(plan, target, None, _nothing)
    assert (target / "big.bin").stat().st_size == 17 * MEBIBYTE


def _grow(path: Path) -> None:
    """Let an update make the file longer."""
    with path.open("ab") as handle:
        handle.write(b"more")


def _shrink(path: Path) -> None:
    """Let an update make the file shorter."""
    os.truncate(path, 1)


@pytest.mark.parametrize("disk", ["sharing", "no_sharing"])
@pytest.mark.parametrize(
    "update",
    [
        pytest.param(_grow, id="longer"),
        pytest.param(_shrink, id="shorter"),
        pytest.param(Path.touch, id="another-time"),
        pytest.param(Path.unlink, id="gone"),
    ],
)
@pytest.mark.parametrize("call", [1, 2, 3], ids=["before-its-turn", "during-the-first", "after-it-was-copied"])
def test_an_update_of_the_game_is_noticed(
    tmp_path: Path, request: pytest.FixtureRequest, disk: str, update: Callable[[Path], object], call: int
) -> None:
    """A mixture of two states of the game never counts as a complete copy.

    Setup: three files; the first one changes at one of the looks for a
    cancellation. A changed time before its turn is the exception: that file is
    copied as it is by then, with the size that was planned.
    """
    request.getfixturevalue(disk)
    for name in ("a.dll", "b.dll", "c.dll"):
        _write(tmp_path / "live" / name, b"content")
    plan = plan_copy(tmp_path / "live")
    changes = _at_call(call, lambda: update(tmp_path / "live/a.dll"))

    if call == 1 and update is Path.touch:
        copy_client(plan, tmp_path / "client", None, changes)
        assert _contents(tmp_path / "client") == _contents(tmp_path / "live")
    else:
        with pytest.raises(InstallationFailedError, match=r"changed.*a\.dll"):
            copy_client(plan, tmp_path / "client", None, changes)


def test_a_file_cut_short_while_it_is_read_is_noticed(tmp_path: Path, no_sharing: None) -> None:
    """A file that ends earlier than planned does not get its name.

    Setup: the file shrinks after its first part was read.
    """
    del no_sharing
    big = tmp_path / "live/big.bin"
    _sparse(big, 9 * MEBIBYTE)
    plan = plan_copy(tmp_path / "live")

    with pytest.raises(InstallationFailedError, match=r"changed.*big\.bin"):
        copy_client(plan, tmp_path / "client", None, _at_call(2, lambda: os.truncate(big, MEBIBYTE)))

    assert not _contents(tmp_path / "client")


@pytest.mark.parametrize(
    ("number", "words"),
    [
        pytest.param(errno.ENOSPC, "disk is full", id="full"),
        pytest.param(errno.EDQUOT, "disk is full", id="quota"),
        pytest.param(errno.EFBIG, "too big", id="too-big"),
        pytest.param(errno.EIO, os.strerror(errno.EIO), id="anything-else"),
    ],
)
def test_a_disk_that_refuses_is_explained_and_the_copy_can_go_on(
    live: Path, tmp_path: Path, no_sharing: None, monkeypatch: pytest.MonkeyPatch, number: int, words: str
) -> None:
    """The message names the file and the reason, nothing half-written stays, and a second call completes it."""
    del no_sharing
    target = tmp_path / "client"

    def refuse(descriptor: int) -> None:
        del descriptor
        raise OSError(number, os.strerror(number))

    with monkeypatch.context() as patch, pytest.raises(InstallationFailedError, match=rf"BEClient\.dll.*{words}"):
        patch.setattr(os, "fsync", refuse)
        copy_client(plan_copy(live), target, None, _nothing)

    assert not _contents(target)
    copy_client(plan_copy(live), target, None, _nothing)
    assert _contents(target) == FILES


def test_a_folder_that_cannot_be_written_is_explained(live: Path, tmp_path: Path) -> None:
    """A missing permission is named in plain words, together with the file."""
    target = tmp_path / "client"
    (target / "BattlEye").mkdir(parents=True)
    (target / "BattlEye").chmod(0o555)

    with pytest.raises(InstallationFailedError, match=r"BEClient\.dll.*not allowed"):
        copy_client(plan_copy(live), target, None, _nothing)


def test_a_game_that_cannot_be_read_any_more_is_explained(live: Path, tmp_path: Path) -> None:
    """A missing permission on the original is no update of the game and is named as what it is."""
    plan = plan_copy(live)
    (live / "BattlEye").chmod(0o000)

    try:
        with pytest.raises(InstallationFailedError, match=r"BEClient\.dll.*cannot be read.*not allowed"):
            copy_client(plan, tmp_path / "client", None, _nothing)
    finally:
        (live / "BattlEye").chmod(0o755)


def test_a_copy_that_cannot_be_saved_is_not_reported_as_complete(live: Path, tmp_path: Path) -> None:
    """The copy only counts when the disk confirmed all of it, which it cannot for a folder nobody may open.

    Setup: everything is there already, so nothing but the last confirmation is left.
    """
    target = tmp_path / "client"
    plan = plan_copy(live)
    copy_client(plan, target, None, _nothing)
    target.chmod(0o311)

    try:
        with pytest.raises(InstallationFailedError, match="could not be saved.*not allowed"):
            copy_client(plan, target, None, _nothing)
    finally:
        target.chmod(0o755)
